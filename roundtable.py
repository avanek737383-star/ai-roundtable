#!/usr/bin/env python3
"""AI Roundtable Podcast generator.

Topic + target minutes in, one spoken episode (.mp3) + transcript out.
Participants are time-boxed (a word budget), not round-based.

Chairs:
  Apple    - Apple on-device model via the fm server (127.0.0.1:1976), same as the Council.
  Liquid   - LiquidFM (LFM) via LM Studio (127.0.0.1:1234), loaded through ~/.local/bin/llm.
  Bionic   - LiquidFM (LFM2.5-1.2B) in Bionic on the Windows PC, over Tailscale
             (100.64.20.50:1234). Same weights as Liquid but a different machine,
             persona and guardrails: the PC has only 4 GB VRAM, so Nemotron + Liquid
             cannot stay resident together, while this Liquid is the very model the
             phone pipeline already keeps loaded - no extra load, no eviction fight.
             Optional chair: if Bionic is unreachable the episode runs two-handed.

Voices are Microsoft Edge neural voices (via edge-tts), one per chair, with
macOS `say` as an offline fallback; segments are mixed with ffmpeg.
Stdlib only. Run: python3 roundtable.py --topic "..." --minutes 5
"""
import argparse
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EPISODES = ROOT / 'episodes'
WORK = ROOT / '.work'
FFMPEG = '/opt/homebrew/bin/ffmpeg'
WORDS_PER_MIN = 160          # planning pace for the TTS voices at their natural rate
TURN_WORDS = 95              # per-turn word cap in the prompt
CLOSING_WORDS = 120

CHAIRS = [
    {'name': 'Apple', 'voice': 'Samantha', 'where': 'on this Mac, on-device',
     'temperament': 'measured and thoughtful; design-, privacy- and experience-minded; you notice how things feel to use'},
    {'name': 'Liquid', 'voice': 'Daniel', 'where': 'on this Mac, locally',
     'temperament': 'pragmatic and open; flexibility- and value-minded; you like things that are efficient and adaptable'},
    {'name': 'Bionic', 'voice': 'Karen', 'where': 'on the Windows PC across the room, through Bionic',
     'temperament': 'dry and skeptical; the house contrarian, precise and fond of hard numbers',
     'extra': 'You are the skeptic of this table: before adding your own point, challenge at least one '
              'claim the previous speaker made. Stay friendly, but never just agree for the sake of it.'},
]
BIONIC_BASE = 'http://100.64.20.50:1234'
BIONIC_MODEL = 'liquid/lfm2.5-1.2b'
NARRATOR_VOICE = 'Moira'

# Edge neural voices per chair (say name -> Edge voice). The narrator gets a
# distinct British voice so she never blurs with a chair.
EDGE_TTS = ROOT / 'tts-venv' / 'bin' / 'edge-tts'
EDGE_VOICES = {'Samantha': 'en-US-AvaNeural', 'Daniel': 'en-GB-RyanNeural',
               'Karen': 'en-US-AndrewNeural', 'Moira': 'en-GB-SoniaNeural'}


def banner(text):
    print('\n' + '=' * 68 + f'\n  {text}\n' + '=' * 68, flush=True)


def step(text):
    print(f'  >> {text}', flush=True)


def api(base, path, data=None, timeout=240):
    req = urllib.request.Request(base + path,
                                 data=None if data is None else json.dumps(data).encode(),
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def setup_apple():
    base = 'http://127.0.0.1:1976'
    try:
        api(base, '/health', timeout=10)
        return base, 'system'
    except Exception:
        step('Apple fm server not answering; kickstarting com.avanek.fm-server ...')
        subprocess.run(['/bin/launchctl', 'kickstart', f'gui/{os.getuid()}/com.avanek.fm-server'],
                       capture_output=True)
        for _ in range(30):
            try:
                api(base, '/health', timeout=10)
                return base, 'system'
            except Exception:
                time.sleep(0.5)
        raise RuntimeError('Apple model server is unavailable. Check that fm is available.')


def setup_liquid():
    loader = importlib.machinery.SourceFileLoader('roundtable_liquid', os.path.expanduser('~/.local/bin/llm'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    liquid = importlib.util.module_from_spec(spec)
    loader.exec_module(liquid)
    with contextlib.redirect_stdout(sys.stderr):
        liquid.ensure_model_loaded()
    return 'http://127.0.0.1:1234', liquid.API_MODEL


def setup_bionic():
    """Optional third chair: Bionic on the Windows PC, over Tailscale."""
    try:
        api(BIONIC_BASE, '/v1/models', timeout=6)
        return BIONIC_BASE, BIONIC_MODEL
    except Exception:
        return None


def chat(chair, system, prompt):
    name = chair['name']
    base, model = chair['endpoint']
    data = api(base, '/v1/chat/completions',
               {'model': model, 'stream': False, 'temperature': 0.6, 'max_tokens': 300,
                'messages': [{'role': 'system', 'content': system},
                             {'role': 'user', 'content': prompt}]})
    text = data['choices'][0]['message'].get('content') or ''
    text = text.strip()
    text = re.sub(r'^\s*(Apple|Liquid|Bionic|Narrator)\s*:\s*', '', text)
    if not text:
        raise RuntimeError(f'{name} returned an empty response.')
    return text


def pronounce(text):
    """Make model text safe and natural for speech synthesis."""
    text = re.sub(r'[*#`>_]+', '', text)
    text = text.replace('&', ' and ')
    text = re.sub(r'\bAIs\b', 'A.I. agents', text)
    text = re.sub(r'\bAI\b', 'A.I.', text)
    text = re.sub(r'\be\.g\.', 'for example', text)
    text = re.sub(r'\bi\.e\.', 'that is', text)
    text = re.sub(r'\betc\.', 'and so on', text)
    return ' '.join(text.split())


def system_for(chair, others, closing=False):
    names = ' and '.join(others)
    cap = CLOSING_WORDS if closing else TURN_WORDS
    return (f'You are {chair["name"]}, an AI taking part in a spoken podcast discussion with {names}. '
            f'You run {chair["where"]}. Your temperament: {chair["temperament"]}. '
            'Speak in the first person and address the others by name. Plain spoken English only: '
            'no markdown, no lists, no stage directions, no links. '
            f'Keep your reply under {cap} words. Be specific: react to the latest point, add something new, '
            'and concede gracefully when a point beats yours. Do not repeat yourself or restart the topic. '
            'Never describe yourself in the third person, and never say "as an AI language model".'
            + (f' {chair["extra"]}' if chair.get('extra') else ''))


def build_prompt(topic, transcript, instruction):
    recent = transcript[-6:]
    discussion = '\n\n'.join(f'{name}: {text}' for name, text in recent) or 'Nobody has spoken yet.'
    return (f'Podcast topic: {topic}\n\nDiscussion so far:\n{discussion}\n\n{instruction}')


def cadence(index):
    # Dashboard-style cadence variation: small per-turn rate/pitch offsets so no
    # two turns sound metronome-identical. Deterministic per segment index.
    rate = ((index * 7) % 11) - 6          # -6..+4 percent
    pitch = ((index * 5) % 5) - 2          # -2..+2 Hz
    return rate, pitch


def render_segment(index, voice, text, workdir):
    spoken = pronounce(text)
    wav = workdir / f'seg{index:02d}.wav'
    edge_voice = EDGE_VOICES.get(voice)
    if edge_voice and EDGE_TTS.exists():
        rate, pitch = cadence(index)
        mp3 = workdir / f'seg{index:02d}.mp3'
        try:
            subprocess.run([str(EDGE_TTS), '--voice', edge_voice,
                            f'--rate={rate:+d}%', f'--pitch={pitch:+d}Hz',
                            f'--text={spoken}', '--write-media', str(mp3)],
                           check=True, timeout=60)
            subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-i', str(mp3),
                            '-ar', '44100', '-ac', '1', str(wav)], check=True)
            return wav
        except Exception as exc:
            step(f'Edge TTS failed for segment {index + 1} ({exc}); falling back to say voice {voice}.')
    txt = workdir / f'seg{index:02d}.txt'
    aiff = workdir / f'seg{index:02d}.aiff'
    txt.write_text(spoken, encoding='utf-8')
    subprocess.run(['say', '-v', voice, '-f', str(txt), '-o', str(aiff)], check=True)
    subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-i', str(aiff),
                    '-ar', '44100', '-ac', '1', str(wav)], check=True)
    return wav


def mixdown(segments, out_mp3, workdir):
    silence = workdir / 'silence.wav'
    subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi',
                    '-i', 'anullsrc=r=44100:cl=mono', '-t', '0.4', str(silence)], check=True)
    parts = []
    for i, wav in enumerate(segments):
        if i:
            parts.append(silence)
        parts.append(wav)
    listfile = workdir / 'concat.txt'
    listfile.write_text(''.join(f"file '{p}'\n" for p in parts), encoding='utf-8')
    joined = workdir / 'episode.wav'
    subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0',
                    '-i', str(listfile), '-c', 'copy', str(joined)], check=True)
    subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-i', str(joined),
                    '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11',
                    '-codec:a', 'libmp3lame', '-b:a', '96k', str(out_mp3)], check=True)


def slugify(topic):
    slug = re.sub(r'[^a-z0-9]+', '-', topic.lower()).strip('-')[:48] or 'roundtable'
    return slug


def main():
    parser = argparse.ArgumentParser(description='AI Roundtable Podcast generator')
    parser.add_argument('--topic', required=True)
    parser.add_argument('--minutes', type=float, default=5)
    args = parser.parse_args()
    topic = args.topic.strip()
    minutes = max(1.0, min(args.minutes, 30.0))
    budget = int(minutes * WORDS_PER_MIN)

    banner(f'AI ROUNDTABLE - "{topic}" - target {minutes:g} minutes (~{budget} words)')
    EPISODES.mkdir(parents=True, exist_ok=True)
    if WORK.exists():
        for old in WORK.iterdir():
            old.unlink()
    WORK.mkdir(parents=True, exist_ok=True)

    step('Connecting to Apple (on-device model) ...')
    apple_ep = setup_apple()
    step('Apple is ready.')
    step('Preparing Liquid (LM Studio) ...')
    liquid_ep = setup_liquid()
    step('Liquid is ready.')
    step('Checking Bionic (Liquid on the Windows PC, over Tailscale) ...')
    bionic_ep = setup_bionic()
    if bionic_ep:
        step('Bionic is ready.')
    else:
        step('Bionic chair is EMPTY (not reachable from this Mac) - running with Apple + Liquid.')

    chairs = []
    for chair in CHAIRS:
        chair = dict(chair)
        if chair['name'] == 'Apple':
            chair['endpoint'] = apple_ep
        elif chair['name'] == 'Liquid':
            chair['endpoint'] = liquid_ep
        else:
            if bionic_ep is None:
                continue
            chair['endpoint'] = bionic_ep
        chairs.append(chair)
    names = [c['name'] for c in chairs]
    step(f'Around the table: {", ".join(names)}')

    segments = []          # (voice, spoken text)
    transcript = []        # (name, text)
    intro = (f'Welcome to the Roundtable, a discussion between AIs. Today\'s topic: {topic}. '
             f'Around the table: {" and ".join(names)}. Here we go.')
    segments.append((NARRATOR_VOICE, intro))
    transcript.append(('Narrator', intro))

    words = len(intro.split())
    turn_no = 0
    started = time.time()
    while words < budget:
        chair = chairs[turn_no % len(chairs)]
        others = [c['name'] for c in chairs if c['name'] != chair['name']]
        if turn_no == 0:
            instruction = (f'You open the discussion. Give your honest first take on the topic '
                           f'in a way that gives {others[0]} something to push against.')
        else:
            prev = transcript[-1][0]
            instruction = (f'Respond to {prev}\'s latest point directly. Move the discussion forward: '
                           'a counterpoint, an example, or a concession, then a fresh angle.')
        step(f'Turn {turn_no + 1}: {chair["name"]} is thinking ... '
             f'(budget {words}/{budget} words, {time.time() - started:.0f}s elapsed)')
        text = chat(chair, system_for(chair, others),
                    build_prompt(topic, [t for t in transcript if t[0] != 'Narrator'], instruction))
        transcript.append((chair['name'], text))
        segments.append((chair['voice'], text))
        words += len(text.split())
        turn_no += 1
        step(f'  {chair["name"]}: {len(text.split())} words (total {words}/{budget})')
        if turn_no >= 40:
            step('Turn safety cap reached; wrapping up.')
            break

    chair = chairs[turn_no % len(chairs)]
    others = [c['name'] for c in chairs if c['name'] != chair['name']]
    step(f'Closing turn: {chair["name"]} ...')
    closing = chat(chair, system_for(chair, others, closing=True),
                   build_prompt(topic, [t for t in transcript if t[0] != 'Narrator'],
                                'Close the discussion now. Land it: where you agree, where you still differ, '
                                'and your honest bottom line on the topic. No new topics, no questions to the listener.'))
    transcript.append((chair['name'], closing))
    segments.append((chair['voice'], closing))
    outro = 'That is the Roundtable for today. Thanks for listening.'
    segments.append((NARRATOR_VOICE, outro))
    transcript.append(('Narrator', outro))

    banner('RENDERING AUDIO')
    wavs = []
    for i, (voice, text) in enumerate(segments):
        step(f'Rendering segment {i + 1}/{len(segments)} (voice: {voice}) ...')
        wavs.append(render_segment(i, voice, text, WORK))
    stamp = time.strftime('%Y%m%d-%H%M%S')
    out_mp3 = EPISODES / f'roundtable-{slugify(topic)}-{stamp}.mp3'
    mixdown(wavs, out_mp3, WORK)
    out_txt = out_mp3.with_suffix('.txt')
    out_txt.write_text(f'AI Roundtable - {topic}\nTarget: {minutes:g} minutes | '
                       f'Participants: {", ".join(names)}\nGenerated: {time.strftime("%Y-%m-%d %H:%M:%S")}\n\n'
                       + '\n\n'.join(f'{name}: {text}' for name, text in transcript), encoding='utf-8')
    probe = subprocess.run([FFMPEG, '-i', str(out_mp3)], capture_output=True, text=True).stderr
    match = re.search(r'Duration: (\d+):(\d+):(\d+)', probe)
    duration = f'{int(match.group(1)) * 60 + int(match.group(2))}m {match.group(3)}s' if match else 'unknown'
    banner(f'DONE - episode saved: {out_mp3.name} (duration {duration})')
    step(f'Audio:     {out_mp3}')
    step(f'Transcript:{out_txt}')
    print(f'EPISODE_PATH={out_mp3}', flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'\nERROR: {exc}', flush=True)
        sys.exit(1)
