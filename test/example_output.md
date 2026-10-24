# EFaligner 출력 예시

## 단일 단어 (STATUTE)

### Input
- Audio: test/BREY00538.wav (4.54초)
- Text: STATUTE

### Output TextGrid
**Phone tier (8 intervals):**
- sil: 0.012 → 1.110 (1.098초)
- S: 1.110 → 1.260
- T: 1.260 → 1.290
- AE1: 1.290 → 1.449
- CH: 1.449 → 1.629
- UW0: 1.629 → 1.709
- T: 1.709 → 1.768
- sil: 1.768 → 4.542 (2.774초)

**Word tier (3 intervals):**
- sil: 0.012 → 1.110
- STATUTE: 1.110 → 1.768
- sil: 1.768 → 4.542

## 주요 개선사항

### 1. sil/sp 통합 처리
- HTK 출력의 `sil`과 `sp`를 모두 인식
- 일관되게 `sil` 레이블로 통일

### 2. 정확한 단어 경계
- 각 단어의 실제 끝 시간 사용
- 이전: 다음 단어의 시작 시간을 끝으로 잘못 사용
- 수정: 마지막 phone의 끝 시간 사용

### 3. 침묵 구간 분리
- 단어 끝의 침묵을 별도 interval로 분리
- 문장 앞뒤 침묵도 정확하게 표현
