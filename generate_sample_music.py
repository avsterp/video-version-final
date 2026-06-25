from pathlib import Path
import math, wave, struct

MUSIC_DIR = Path(__file__).parent / 'music'
MUSIC_DIR.mkdir(exist_ok=True)
SAMPLE_RATE = 22050
DURATION = 20
PRESETS = {
    'upbeat': (128, [262, 330, 392, 523], 131, 'tri'),
    'heroic': (108, [196, 247, 294, 392], 98, 'sine'),
    'dramatic': (82, [175, 208, 262, 349], 87, 'sine'),
    'retro': (118, [220, 277, 330, 440], 110, 'square'),
    'chill': (74, [262, 294, 349, 392], 131, 'tri'),
}

def osc(freq, t, kind):
    s = math.sin(2 * math.pi * freq * t)
    if kind == 'square':
        return 1.0 if s >= 0 else -1.0
    if kind == 'tri':
        return 2 * abs(2 * ((freq * t) % 1) - 1) - 1
    return s

def write_track(name, tempo, scale, bass_freq, kind):
    path = MUSIC_DIR / f'{name}.wav'
    beat = 60 / tempo
    total = SAMPLE_RATE * DURATION
    with wave.open(str(path), 'w') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        frames = bytearray()
        for i in range(total):
            t = i / SAMPLE_RATE
            step = int(t / beat)
            local = (t % beat) / beat
            note = scale[(step // 2 + step // 8) % len(scale)]
            melody = 0.22 * osc(note, t, kind) * (0.45 + 0.55 * ((1-local) ** 1.5))
            bass = 0.17 * math.sin(2 * math.pi * bass_freq * (1 if (step//4)%2==0 else 1.5) * t)
            kick = 0.35 * math.sin(2 * math.pi * (70 - 25 * local) * t) * max(0, 1 - local * 7)
            hat = 0.035 * math.sin(2 * math.pi * 6800 * t) * (1 if int(t/(beat/2))%2==0 else 0.2)
            sample = max(-1, min(1, melody + bass + kick + hat))
            frames.extend(struct.pack('<h', int(sample * 22000)))
        wav.writeframes(frames)

for name, args in PRESETS.items():
    write_track(name, *args)
print('Royalty-free placeholder music samples ready in ./music')
