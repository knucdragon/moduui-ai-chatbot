# 모두의 창업 불인정 안내 AI 챗봇 (Firebase)

- 도전자 화면: `https://yutech-moduui-chat.web.app/`
- 관리자 페이지: `https://yutech-moduui-chat.web.app/admin`

## 구성
- Firebase Hosting: 도전자 화면(`public/index.html`), 관리자 페이지(`public/admin.html`)
- Cloud Functions(서울, Python): `/api/**` — 본인 확인(성명·닉네임·전화번호 3중 일치), AI 답변, 관리 기능
- Firestore(서울): 설정·가이드·명단·상담 기록 — 브라우저 직접 접근은 보안 규칙으로 전부 차단
- 배포: `main`에 올리면 GitHub Actions가 시험 후 자동 배포(Workload Identity, 비밀 키 파일 없음)

## 처음 설정(관리자 페이지)
1. 관리자 로그인 → 설정 → **OpenAI API 키** 저장, **관리자 비밀번호 바꾸기**
2. 자료 → 가이드(PDF·HWPX 등) 올리기 → 조문 찾기 시험
3. 자료 → 불인정 내역 명단(양식 내려받기) 올리기 — 성명·닉네임·전화번호·불인정금액 필수
4. 설정 → 담당자 공지(소명 기한·제출 방법)
5. 홈 → 도전자 접속 주소를 통보 문자에 넣기

## 답변 방식
- AI가 인용한 조문을 서버가 가이드 원문과 대조 → 원문만 화면에 표시(지어낸 조문 차단)
- 근거가 없으면 설명 대신 담당자 확인 안내

## 내 PC에서 시험 실행
```
cd functions && pip install -r requirements.txt && cd ..
STORE=json ADMIN_PASSWORD=test python -m uvicorn app.web:app --app-dir functions --port 8000
```

## 아이디어 진단(공개 페이지)
- 주소: `https://yutech-moduui-chat.web.app/idea` (정식 공개 전까지 검색 제외)
- 화면 `public/idea.html`, 서버 `functions/app/idea.py`, 관리자 화면 `심층진단` 탭
- **간단진단하기**: 브라우저 안에서만 처리하고 서버로 보내지 않음
- **AI 심층진단하기**: 닉네임·비밀번호·아이디어를 접수해 모아 둠. 서버는 AI를 부르지 않으므로 API 비용이 없음
- **AI 심층진단 결과보기**: 닉네임과 비밀번호가 모두 맞는 본인에게만 보여 줌. 10분 동안 5번 틀리면 잠금
- 담당자 순서: 심층진단 탭 → 진단하기(한 건 또는 5건씩) → 챗GPT 임시 채팅에 붙여넣기 → 답변 복사 → 복사한 답변 가져오기 → 확인·수정 → 등록. 요청문과 답변은 모두 한글 형식
- 접수하면 '24시간 이후에 다시 접속해 주세요'라고 안내하고(시간은 설정에서 바꿈), 도전자가 결과를 본 시각과 횟수를 표시함
- 비밀번호는 해시로만 저장함(담당자도 알 수 없음). 접수한 글은 90일 뒤 자동 삭제
- 하루 최대 접수 건수(처음 50건), 접수 여부, 결과 확인 안내 시간은 설정 탭에서 바꿈

## 관리자 비밀번호를 잊었을 때
로그인 화면 → 비밀번호를 잊었어요 → Firebase에서 코드 보기(프로젝트를 만든 구글 계정으로 로그인, `config/password_reset`의 `code`) → 새 비밀번호 지정. 코드는 30분 동안 한 번만 쓸 수 있음

