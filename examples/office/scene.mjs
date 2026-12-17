// office/scene.mjs

// Pure exports
export function layoutAgents(agents) {
  return agents.map((agent, index) => ({
    ...agent,
    x: 40 + (index % 4) * 160,
    y: 70 + Math.floor(index / 4) * 140
  }));
}

export function selectAgent(agents, id) {
  return agents.find(agent => agent.id === id) || null;
}

export function controlRequest(action, data = {}) {
  switch (action) {
    case 'create':
      if (!data.goal) throw new Error('Goal is required for create action');
      return { path: '/v1/tasks', body: { goal: data.goal } };
    case 'stop':
      return { path: '/v1/stop', body: {} };
    case 'resume':
      if (!data.id) throw new Error('ID is required for resume action');
      return { path: `/v1/tasks/${encodeURIComponent(data.id)}/resume`, body: {} };
    case 'approve':
      if (!data.id || !data.hash) throw new Error('ID and hash are required for approve action');
      return { path: `/v1/approvals/${encodeURIComponent(data.id)}`, body: { hash: data.hash } };
    default:
      throw new Error('Unsupported action');
  }
}

// DOM binding
export async function mountOffice(root, fetchFn = globalThis.fetch) {
  const officeCanvas = root.getElementById('officeCanvas');
  const connectButton = root.getElementById('connectButton');
  const agentList = root.getElementById('agentList');
  const agentDetails = root.getElementById('agentDetails');
  const taskGoal = root.getElementById('taskGoal');
  const taskId = root.getElementById('taskId');
  const approvalId = root.getElementById('approvalId');
  const approvalHash = root.getElementById('approvalHash');
  const createButton = root.getElementById('createButton');
  const stopButton = root.getElementById('stopButton');
  const resumeButton = root.getElementById('resumeButton');
  const approveButton = root.getElementById('approveButton');
  const priorityButton = root.getElementById('priorityButton');
  const reassignButton = root.getElementById('reassignButton');

  let agents = [];

  const disableControls = () => {
    createButton.disabled = true;
    stopButton.disabled = true;
    resumeButton.disabled = true;
    approveButton.disabled = true;
    priorityButton.disabled = true;
    reassignButton.disabled = true;
  };

  const enableControls = () => {
    createButton.disabled = false;
    stopButton.disabled = false;
    resumeButton.disabled = false;
    approveButton.disabled = false;
    priorityButton.disabled = true;
    reassignButton.disabled = true;
  };

  const drawAgents = () => {
    const ctx = officeCanvas.getContext('2d');
    ctx.clearRect(0, 0, officeCanvas.width, officeCanvas.height);
    ctx.fillText('연결 안됨 / 확인 불가', 10, 20);

    if (agents.length === 0) return;

    ctx.fillText('Department 1', 40, 50);
    ctx.fillText('Department 2', 200, 50);
    ctx.fillText('Department 3', 360, 50);
    ctx.fillText('Department 4', 520, 50);

    agents.forEach(agent => {
      ctx.fillStyle = 'lightgray';
      ctx.fillRect(agent.x, agent.y, 120, 80);
      ctx.fillStyle = 'black';
      ctx.fillRect(agent.x + 10, agent.y + 10, 30, 30);
      ctx.fillRect(agent.x + 50, agent.y + 50, 30, 30);
      ctx.fillText(agent.id, agent.x + 70, agent.y + 30);
    });
  };

  const handleAgentClick = (id) => {
    const agent = selectAgent(agents, id);
    if (agent) {
      agentDetails.textContent = `ID: ${agent.id}, Role: ${agent.role}, Status: ${agent.status}`;
    } else {
      agentDetails.textContent = 'Unknown agent';
    }
  };

  const handleConnect = async () => {
    try {
      const statusResponse = await fetchFn('/v1/status');
      if (!statusResponse.ok) {
        throw new Error('Failed to connect');
      }
      await statusResponse.json();

      const agentsResponse = await fetchFn('/v1/agents');
      if (!agentsResponse.ok) {
        throw new Error('Failed to fetch agents');
      }
      const { agents: fetchedAgents } = await agentsResponse.json();

      agents = layoutAgents(fetchedAgents);
      drawAgents();

      agentList.innerHTML = '';
      agents.forEach(agent => {
        const button = document.createElement('button');
        button.textContent = agent.id;
        button.onclick = () => handleAgentClick(agent.id);
        agentList.appendChild(button);
      });

      enableControls();
    } catch (error) {
      disableControls();
      console.error('Connection failed:', error);
    }
  };

  const handleControl = async (action) => {
    try {
      const { path, body } = controlRequest(action, {
        goal: taskGoal.value,
        id: action === 'approve' ? approvalId.value : taskId.value,
        hash: approvalHash.value
      });

      const response = await fetchFn(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });

      if (!response.ok) {
        throw new Error('Control request failed');
      }

      const result = await response.json();
      console.log('Control request succeeded:', result);
    } catch (error) {
      console.error('Control request failed:', error);
    }
  };

  connectButton.onclick = handleConnect;

  const controlButtons = [['createButton', 'create'], ['stopButton', 'stop'], ['resumeButton', 'resume'], ['approveButton', 'approve']];
  controlButtons.forEach(([buttonId, action]) => {
    const button = root.getElementById(buttonId);
    button.onclick = () => handleControl(action);
  });

  officeCanvas.onclick = (event) => {
    const rect = officeCanvas.getBoundingClientRect();
    const x = (event.clientX - rect.left) * officeCanvas.width / rect.width;
    const y = (event.clientY - rect.top) * officeCanvas.height / rect.height;

    const selectedAgent = agents.find(agent => x >= agent.x && x < agent.x + 120 && y >= agent.y && y < agent.y + 80);
    if (selectedAgent) {
      handleAgentClick(selectedAgent.id);
    }
  };

  disableControls();
}

// Call mountOffice if in a browser environment
if (typeof document !== 'undefined') {
  mountOffice(document);
}