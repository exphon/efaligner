# EFaligner 운영 서버

주소: https://efaligner.tyoon.net

## 설치

현재 서버용 설정입니다. 실행 계정은 `tyoon`, 경로는 `/var/www/html/efaligner`,
내부 포트는 `127.0.0.1:5021`입니다. KFaligner 서비스와 별도로 실행됩니다.

준비된 환경을 운영 서비스로 등록하려면 서버 터미널에서 실행합니다.

```bash
sudo bash /var/www/html/efaligner/deploy/install.sh
```

이 명령은 기존 설정을 `/var/backups/efaligner.*`에 백업하고,
부모 사이트 `tyoon.net/efaligner/`의 직접 파일 접근을 차단합니다.
그런 다음 systemd 서비스 등록, Let's Encrypt 인증서 발급,
HTTP→HTTPS 리디렉션, 자동 갱신 타이머를 설정합니다.
기존 Let's Encrypt 계정과 `/var/lib/letsencrypt` webroot를 사용합니다.
설치 전 직접 실행한 이 앱의 Gunicorn 데몬은 PID와 작업 경로를 확인한 뒤 종료합니다.
서비스가 이미 등록되어 있으면 재시작합니다.

## 실행 환경

- Python 3.12 `.venv/` (기존의 Python 3.9 `venv/`는 사용하지 않음)
- HTK: `/home/tyoon/htk_install/bin`
- SoX: `/usr/bin/sox`
- FFmpeg: `/home/tyoon/miniconda3/envs/espnet/bin/ffmpeg`
- Whisper 영어 모델: `medium.en`, `.cache/whisper/`에 저장
- PyTorch CUDA 12.6, `.env`의 `WHISPER_DEVICE=cuda` 사용 (앱은 실패 시 CPU 폴백)
- NLTK: `/home/tyoon/.local/share/efaligner/nltk_data`에 발음 사전과 영어 품사 태거 설치
- 사용자 DB·기존 업로드·결과는 `webapp/data/` 유지
- 공유 `tmp/`와 `dict.local` 충돌을 피하기 위해 sync worker 1개 사용

환경 재생성 시:

```bash
cd /var/www/html/efaligner
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-lock.txt --extra-index-url https://download.pytorch.org/whl/cu126
# .env.example을 참고하여 .env를 설정하고 32자 이상의 임의 FLASK_SECRET_KEY를 지정
# 기존 .env는 덮어쓰지 말 것
```

NLTK 데이터 재설치 시 (tyoon 계정):

```bash
mkdir -p /home/tyoon/.local/share/efaligner/nltk_data
chmod 700 /home/tyoon/.local/share/efaligner /home/tyoon/.local/share/efaligner/nltk_data
.venv/bin/python -m nltk.downloader -d /home/tyoon/.local/share/efaligner/nltk_data cmudict averaged_perceptron_tagger averaged_perceptron_tagger_eng
```

Whisper 모델은 처음 전사할 때 자동 다운로드합니다. 현재 서버에는 미리 캐시했습니다.
설치 스크립트는 Python 패키지를 재설치하거나 사용자 DB를 초기화하지 않습니다.

## 운영

```bash
sudo systemctl status efaligner
sudo journalctl -u efaligner -n 80 --no-pager
sudo systemctl reload efaligner     # 앱 코드/.env 변경 적용
sudo systemctl restart efaligner    # 전체 재시작
sudo certbot renew --dry-run
curl -I https://efaligner.tyoon.net/login
```

`.env`는 비공개(0600)로 유지하고 Git에 추가하지 않습니다.
HTTPS 프록시 설정과 Secure 쿠키는 서비스의 `EFALIGNER_HTTPS=1`일 때 활성화됩니다.
`.env`에 `EFALIGNER_HTTPS=0`을 넣으면 서비스 설정을 덮어쓰므로 운영에서는 해당 항목을 생략하거나 1로 지정합니다.
인증서 갱신 후 Nginx를 다시 읽도록 deploy hook을 설치합니다.

로컬 HTTP 개발 실행: `bash start_webapp.sh` (운영 서비스와 동시에 실행하지 않음).
이때 `.env`에 `EFALIGNER_HTTPS=1`이 있으면 로그인 쿠키가 HTTPS 전용이 됩니다.
