// Fixed display roster, mirrored from nexus/organization.py.
//
// The roster is a logical profile layer: name, skin, team and role always
// exist, whether or not the local server answers. It carries no task,
// approval or activity data, so an offline page never invents work.
// tests/test_task_board.py checks every row against the real organization.

const OFFLINE = [
  ['HQ-0', 'HQ', 'head', '총괄 기획', 'local_planner'],
  ['T1-L', 'T1', 'lead', '유튜브 운영 팀장', 'local_general'],
  ['T1-1', 'T1', 'member', '시장·트렌드 조사', 'local_general'],
  ['T1-2', 'T1', 'member', '대본 작성', 'local_general'],
  ['T1-3', 'T1', 'member', '영상·음성 제작', 'local_general'],
  ['T1-4', 'T1', 'member', '편집·썸네일', 'local_general'],
  ['T1-5', 'T1', 'member', '채널 운영·분석', 'local_general'],
  ['T2-L', 'T2', 'lead', '개발 팀장', 'local_code'],
  ['T2-1', 'T2', 'member', '요구사항·설계', 'local_code'],
  ['T2-2', 'T2', 'member', '백엔드·플러그인', 'local_code'],
  ['T2-3', 'T2', 'member', '프론트·UI', 'local_code'],
  ['T2-4', 'T2', 'member', '앱·통합', 'local_code'],
  ['T2-5', 'T2', 'member', '빌드·유지보수', 'local_code'],
  ['T3-L', 'T3', 'lead', '블로그 운영 팀장', 'local_general'],
  ['T3-1', 'T3', 'member', '키워드 분석', 'local_general'],
  ['T3-2', 'T3', 'member', '자료 조사', 'local_general'],
  ['T3-3', 'T3', 'member', '원고 작성', 'local_general'],
  ['T3-4', 'T3', 'member', '편집·SEO', 'local_general'],
  ['T3-5', 'T3', 'member', '운영·분석', 'local_general'],
  ['T4-L', 'T4', 'lead', 'QA 팀장', 'local_review'],
  ['T4-1', 'T4', 'member', '요구사항 역질문', 'local_review'],
  ['T4-2', 'T4', 'member', '품질 평가', 'local_review'],
  ['T4-3', 'T4', 'member', '결함 재현', 'local_review'],
  ['T4-4', 'T4', 'member', '보안·정책', 'local_review'],
  ['T4-5', 'T4', 'member', '인수 기준 검수', 'local_review'],
  ['T5-L', 'T5', 'lead', '내부 테스트/R&D 팀장', 'local_review'],
  ['T5-1', 'T5', 'member', '기능 실행', 'local_review'],
  ['T5-2', 'T5', 'member', '통합·회귀', 'local_review'],
  ['T5-3', 'T5', 'member', '모델·도구 평가', 'local_review'],
  ['T5-4', 'T5', 'member', '자원·성능', 'local_review'],
  ['T5-5', 'T5', 'member', '개선 실험', 'local_review'],
  ['T6-L', 'T6', 'lead', '투자 팀장', 'local_general'],
  ['T6-1', 'T6', 'member', '주식·ETF 분석', 'local_general'],
  ['T6-2', 'T6', 'member', '코인·온체인 분석', 'local_general'],
  ['T6-3', 'T6', 'member', '거시경제', 'local_general'],
  ['T6-4', 'T6', 'member', '퀀트·백테스트', 'local_general'],
  ['T6-5', 'T6', 'member', '리스크 관리', 'local_general']
];

export const OFFLINE_ROSTER = Object.freeze(OFFLINE.map(
  ([id, team_id, kind, role, model_policy]) => Object.freeze(
    { id, team_id, kind, role, model_policy }
  )
));
