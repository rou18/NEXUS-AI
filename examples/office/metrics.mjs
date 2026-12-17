// office/metrics.mjs

export function displayMetric(value) {
  if (typeof value === 'number' && isFinite(value) && value >= 0) {
    return String(value);
  }
  return '확인 불가';
}

export function frameStats(timestamps) {
  if (timestamps.length < 2) {
    return { fps: null, frameMs: null };
  }

  const first = timestamps[0];
  const last = timestamps[timestamps.length - 1];
  const count = timestamps.length;

  const frameMs = (last - first) / (count - 1);
  const fps = 1000 / frameMs;

  return { fps, frameMs };
}

export function usageView(data) {
  const localCalls = data.local?.calls ?? null;
  const localPromptTokens = data.local?.prompt_tokens ?? null;
  const localOutputTokens = data.local?.output_tokens ?? null;
  const localTokens = (localPromptTokens !== null && localOutputTokens !== null)
    ? localPromptTokens + localOutputTokens
    : null;

  const cloudCalls = data.reserved_calls ?? null;
  const cloudTokens = data.reserved_tokens ?? null;

  return {
    localCalls,
    localTokens,
    cloudCalls,
    cloudTokens,
  };
}

export function mountMetrics(root, fetchFn = globalThis.fetch) {
  if (typeof document === 'undefined') return;

  const refreshButton = root.getElementById('metricsRefresh');
  const usageLocalCalls = root.getElementById('usageLocalCalls');
  const usageLocalTokens = root.getElementById('usageLocalTokens');
  const usageCloudCalls = root.getElementById('usageCloudCalls');
  const usageCloudTokens = root.getElementById('usageCloudTokens');
  const approvalHistory = root.getElementById('approvalHistory');
  const errorHistory = root.getElementById('errorHistory');
  const frameMetrics = root.getElementById('frameMetrics');

  let timestamps = [];

  function collectFrameTimestamps(timestamp) {
    timestamps.push(timestamp);
    if (timestamps.length < 60) {
      requestAnimationFrame(collectFrameTimestamps);
    } else {
      const stats = frameStats(timestamps);
      frameMetrics.dataset.samples = String(timestamps.length);
      frameMetrics.dataset.frameMs = displayMetric(stats.frameMs);
      frameMetrics.textContent = `FPS: ${displayMetric(stats.fps)}, Frame Time: ${displayMetric(stats.frameMs)}ms, Samples: ${timestamps.length}`;
    }
  }

  requestAnimationFrame(collectFrameTimestamps);

  refreshButton.addEventListener('click', async () => {
    try {
      const [usageResponse, approvalsResponse, eventsResponse] = await Promise.all([
        fetchFn('/v1/usage'),
        fetchFn('/v1/approvals'),
        fetchFn('/v1/events?after=0&limit=100')
      ]);

      if (!usageResponse.ok || !approvalsResponse.ok || !eventsResponse.ok) {
        throw new Error('Failed to fetch one or more resources');
      }

      const usageData = await usageResponse.json();
      const approvalsData = await approvalsResponse.json();
      const eventsData = await eventsResponse.json();

      const { localCalls, localTokens, cloudCalls, cloudTokens } = usageView(usageData);

      usageLocalCalls.textContent = displayMetric(localCalls);
      usageLocalTokens.textContent = displayMetric(localTokens);
      usageCloudCalls.textContent = displayMetric(cloudCalls);
      usageCloudTokens.textContent = displayMetric(cloudTokens);

      approvalHistory.textContent = approvalsData.approvals.map(approval => `
        ID: ${approval.id}, Action: ${JSON.stringify(approval.action)}
      `).join('\n');

      errorHistory.textContent = eventsData.events.filter(event => event.type === 'TASK_FAILED' || event.type === 'TASK_BLOCKED').map(event => `
        Type: ${event.type}, Message: ${event.data.message ?? JSON.stringify(event.data)}
      `).join('\n');
    } catch (error) {
      usageLocalCalls.textContent = '확인 불가';
      usageLocalTokens.textContent = '확인 불가';
      usageCloudCalls.textContent = '확인 불가';
      usageCloudTokens.textContent = '확인 불가';

      approvalHistory.textContent = '확인 불가';
      errorHistory.textContent = '확인 불가';
    }
  });
}

if (typeof document !== 'undefined') {
  mountMetrics(document);
}