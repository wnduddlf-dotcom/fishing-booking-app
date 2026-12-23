# 선상낚시 예약 단독 앱 (PWA)

안드로이드 홈 화면에 설치해 주소창 없이 단독 앱처럼 쓸 수 있는 웹앱(PWA) 패키지입니다.
전국 1,664척 선박 검색, 2027 쭈갑 오픈 일정, 날짜·지역·항구별 **실시간 잔여석 조회**가 모두 포함됩니다.

## 구성 파일
- `app.py` — Flask 백엔드 (정적 파일 서빙 + `/api/live`, `/api/live_batch` 실시간 잔여석 조회)
- `static/index.html` — 모바일 우선 PWA 화면
- `static/data.js` — 전국 1,664척 + 2027 쭈갑 오픈 확정 26곳 데이터
- `static/manifest.json`, `static/sw.js` — 단독 앱 설치 및 오프라인 캐시
- `static/icon-192.png`, `static/icon-512.png` — 홈 화면 앱 아이콘
- `render.yaml`, `requirements.txt` — Render 무료 배포 설정

## 무료 배포 후 안드로이드 앱처럼 설치하기 (약 3분)
1. GitHub에 새 저장소(Repository)를 만들고 이 폴더 안의 파일들을 모두 올립니다.
2. [Render](https://render.com)에 GitHub 계정으로 로그인 → **New +** → **Blueprint** 선택 → 올린 저장소를 연결합니다. (Free 플랜 선택)
3. 배포가 끝나면 발급된 `https://xxx.onrender.com` 주소를 안드로이드 **크롬**으로 엽니다.
4. 크롬 오른쪽 위 `⋮` 메뉴 → **홈 화면에 추가 / 앱 설치**를 누르면 아이콘이 생기고 단독 앱처럼 실행됩니다!
   - (참고: Render 무료 플랜은 15분간 접속이 없으면 잠들어서 처음 열 때 20~30초 정도 걸릴 수 있습니다.)

## 로컬에서 테스트하기
```bash
pip install -r requirements.txt
python app.py
# 브라우저에서 http://localhost:5000 열기
```
