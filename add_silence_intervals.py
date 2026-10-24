#!/usr/bin/env python3
"""
TextGrid 후처리: 단어 사이의 침묵 구간을 자동으로 감지하여 추가

Usage:
    python add_silence_intervals.py input.TextGrid input.wav output.TextGrid [--threshold 0.02]
"""

import sys
import wave
import numpy as np
from pathlib import Path


def read_textgrid(filepath):
    """TextGrid 파일을 파싱하여 구조화된 데이터로 반환"""
    with open(filepath, 'r') as f:
        lines = [line.strip() for line in f.readlines()]
    
    # 헤더 정보
    header = lines[:7]
    xmin = float(lines[3])
    xmax = float(lines[4])
    
    # Tier 파싱
    tiers = []
    i = 7
    while i < len(lines):
        if lines[i] == '"IntervalTier"':
            tier_name = lines[i+1].strip('"')
            tier_xmin = float(lines[i+2])
            tier_xmax = float(lines[i+3])
            num_intervals = int(lines[i+4])
            
            intervals = []
            i += 5
            for _ in range(num_intervals):
                start = float(lines[i])
                end = float(lines[i+1])
                label = lines[i+2].strip('"')
                intervals.append({'start': start, 'end': end, 'label': label})
                i += 3
            
            tiers.append({
                'name': tier_name,
                'xmin': tier_xmin,
                'xmax': tier_xmax,
                'intervals': intervals
            })
        else:
            i += 1
    
    return {'header': header, 'xmin': xmin, 'xmax': xmax, 'tiers': tiers}


def analyze_silence(wav_path, start_time, end_time, threshold=0.02):
    """
    WAV 파일의 특정 구간이 침묵인지 분석
    
    Args:
        wav_path: WAV 파일 경로
        start_time: 시작 시간 (초)
        end_time: 끝 시간 (초)
        threshold: 침묵 판단 임계값 (0~1, 낮을수록 엄격)
    
    Returns:
        bool: 침묵이면 True
    """
    with wave.open(wav_path, 'r') as f:
        sr = f.getframerate()
        n_channels = f.getnchannels()
        
        # 구간 추출
        start_frame = int(start_time * sr)
        end_frame = int(end_time * sr)
        f.setpos(start_frame)
        
        n_frames = end_frame - start_frame
        if n_frames <= 0:
            return False
        
        frames = f.readframes(n_frames)
        audio = np.frombuffer(frames, dtype=np.int16)
        
        # 스테레오면 모노로 변환
        if n_channels == 2:
            audio = audio.reshape(-1, 2).mean(axis=1)
        
        # RMS 에너지 계산
        rms = np.sqrt(np.mean(audio.astype(float) ** 2))
        max_possible = 32768.0  # 16-bit max
        normalized_rms = rms / max_possible
        
        return normalized_rms < threshold


def add_silence_intervals(textgrid_data, wav_path, silence_threshold=0.03, silence_duration=0.15):
    """
    단어 경계 부근의 음향을 분석하여 침묵 구간을 감지하고 삽입
    
    전략: 각 단어 경계(끝 부분)를 확인하고, 실제로 침묵이면 그 부분을 잘라내서 sil로 만듦
    
    Args:
        textgrid_data: TextGrid 데이터 구조
        wav_path: WAV 파일 경로
        silence_threshold: 침묵 판단 RMS 임계값
        silence_duration: 감지된 침묵의 길이 (초)
    
    Returns:
        수정된 TextGrid 데이터
    """
    # Word tier 찾기
    word_tier_idx = None
    for i, tier in enumerate(textgrid_data['tiers']):
        if tier['name'] == 'word':
            word_tier_idx = i
    
    if word_tier_idx is None:
        print("Warning: 'word' tier not found")
        return textgrid_data
    
    word_tier = textgrid_data['tiers'][word_tier_idx]
    new_intervals = []
    
    i = 0
    while i < len(word_tier['intervals']):
        current = word_tier['intervals'][i]
        
        # sil이면 그대로 추가
        if current['label'] == 'sil':
            new_intervals.append(current)
            i += 1
            continue
        
        # 다음 interval이 있고, 다음도 sil이 아닌 경우
        if i < len(word_tier['intervals']) - 1:
            next_interval = word_tier['intervals'][i + 1]
            
            if next_interval['label'] != 'sil':
                # 현재 단어 끝 부분이 침묵인지 확인
                boundary = current['end']
                check_start = max(current['start'], boundary - silence_duration)
                check_end = boundary
                
                is_silence_at_end = analyze_silence(wav_path, check_start, check_end, silence_threshold)
                
                if is_silence_at_end:
                    # 현재 단어를 짧게 자르고, 침묵 구간 추가
                    new_intervals.append({
                        'start': current['start'],
                        'end': check_start,
                        'label': current['label']
                    })
                    new_intervals.append({
                        'start': check_start,
                        'end': boundary,
                        'label': 'sil'
                    })
                    i += 1
                    continue
        
        # 침묵이 아니면 그대로 추가
        new_intervals.append(current)
        i += 1
    
    # 업데이트된 intervals로 교체
    textgrid_data['tiers'][word_tier_idx]['intervals'] = new_intervals
    
    return textgrid_data


def write_textgrid(filepath, textgrid_data):
    """TextGrid 데이터를 파일로 저장"""
    with open(filepath, 'w') as f:
        # 헤더
        f.write('File type = "ooTextFile short"\n')
        f.write('"TextGrid"\n')
        f.write('\n')
        f.write(f"{textgrid_data['xmin']}\n")
        f.write(f"{textgrid_data['xmax']}\n")
        f.write('<exists>\n')
        f.write(f"{len(textgrid_data['tiers'])}\n")
        
        # 각 tier
        for tier in textgrid_data['tiers']:
            f.write('"IntervalTier"\n')
            f.write(f'"{tier["name"]}"\n')
            f.write(f"{tier['xmin']}\n")
            f.write(f"{tier['xmax']}\n")
            f.write(f"{len(tier['intervals'])}\n")
            
            for interval in tier['intervals']:
                f.write(f"{interval['start']}\n")
                f.write(f"{interval['end']}\n")
                f.write(f'"{interval["label"]}"\n')


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        sys.exit(1)
    
    input_textgrid = sys.argv[1]
    input_wav = sys.argv[2]
    output_textgrid = sys.argv[3]
    
    # Optional threshold
    threshold = 0.02
    if len(sys.argv) > 4 and sys.argv[4] == '--threshold':
        threshold = float(sys.argv[5])
    
    print(f"Reading TextGrid: {input_textgrid}")
    textgrid_data = read_textgrid(input_textgrid)
    
    print(f"Analyzing silence in: {input_wav}")
    print(f"Silence threshold: {threshold}")
    modified_data = add_silence_intervals(textgrid_data, input_wav, threshold)
    
    print(f"Writing modified TextGrid: {output_textgrid}")
    write_textgrid(output_textgrid, modified_data)
    
    # 통계
    original_word_count = len(textgrid_data['tiers'][1]['intervals'])
    modified_word_count = len(modified_data['tiers'][1]['intervals'])
    added_silences = modified_word_count - original_word_count
    
    print(f"\n✅ Complete!")
    print(f"  Original intervals: {original_word_count}")
    print(f"  Modified intervals: {modified_word_count}")
    print(f"  Added silences: {added_silences}")


if __name__ == '__main__':
    main()
