import wave
import numpy as np

wav_file = 'webapp/data/uploads/0e0481102baa/words_all.wav'
with wave.open(wav_file, 'r') as f:
    sr = f.getframerate()
    frames = f.readframes(f.getnframes())
    audio = np.frombuffer(frames, dtype=np.int16)

# 단어 경계에서 에너지 확인 (0.8225초 = SIT 끝)
sample_822 = int(0.8225 * sr)
window = 1600  # 0.1초
segment = audio[sample_822-window:sample_822+window]
energy = np.abs(segment).mean()
print(f"Energy around 0.8225s (between PEACH and SIT): {energy:.2f}")

# 0.9125초 (SIT 끝, PEN 시작)
sample_912 = int(0.9125 * sr)
segment = audio[sample_912-window:sample_912+window]
energy = np.abs(segment).mean()
print(f"Energy around 0.9125s (between SIT and PEN): {energy:.2f}")

# 중간 침묵 (2.9225초 이후)
sample_end = int(2.9225 * sr)
segment = audio[sample_end:sample_end+sr]  # 1초
energy = np.abs(segment).mean()
print(f"Energy at 2.9225s (after SOFA): {energy:.2f}")
