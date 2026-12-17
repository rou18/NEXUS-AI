# 로컬 AI가 작성한 Office 프로토타입

원본 승인 작업의 실제 결과 사본. 코어가 파일 검사와 로컬 Critic 검토 후 workspace/office에 적용한 바이트 그대로다.
Node 테스트는 순수 함수/가짜 전송 fixture 검사이며 실제 운영 연결 시험이 아니다.
브라우저 모듈은 정적 HTTP 제공이 필요하다. 파일 더블클릭만으로 운영 API에 연결되지 않는다.
운영 인증 중계·우선순위·재할당은 미구현이다. 제어 토큰을 넣거나 CORS를 해제해 우회하지 말 것.
전체 상태와 한계는 루트의 DEVELOPMENT_STATUS.md와 KNOWN_ISSUES.md를 따른다.
