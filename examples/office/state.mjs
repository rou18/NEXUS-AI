export const initialState = {
  status: 'connecting',
  team: 'NEXUS AI 팀',
  task: '확인 불가',
  details: '미확인',
  timeline: '미확인'
};

export function updateStatus(newStatus) {
  return {
    ...initialState,
    status: newStatus
  };
}

export function updateTask(newTask) {
  return {
    ...initialState,
    task: newTask
  };
}

export function updateDetails(newDetails) {
  return {
    ...initialState,
    details: newDetails
  };
}

export function updateTimeline(newTimeline) {
  return {
    ...initialState,
    timeline: newTimeline
  };
}