const OWNER = "endlessroadddd";
const REPO = "cex-campaign-monitor";
const WORKFLOW = "digest.yml";
const BRANCH = "main";

const delay = (milliseconds) =>
  new Promise((resolve) => setTimeout(resolve, milliseconds));

async function dispatch(token) {
  const url =
    `https://api.github.com/repos/${OWNER}/${REPO}/actions/workflows/${WORKFLOW}/dispatches`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      "User-Agent": "cex-campaign-monitor-scheduler",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      ref: BRANCH,
      inputs: { send: "true" },
    }),
  });

  if (response.status !== 204) {
    // Do not include response bodies: avoid leaking repository or auth details
    // into scheduled invocation logs.
    throw new Error(`GitHub workflow dispatch failed with HTTP ${response.status}`);
  }
}

export default {
  async scheduled(controller, env) {
    if (!env.GITHUB_DISPATCH_TOKEN) {
      throw new Error("GITHUB_DISPATCH_TOKEN is not configured");
    }

    let lastError;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        await dispatch(env.GITHUB_DISPATCH_TOKEN);
        console.log(`Workflow dispatched for scheduled cron ${controller.cron}`);
        return;
      } catch (error) {
        lastError = error;
        if (attempt < 2) await delay(1000 * 2 ** attempt);
      }
    }

    throw lastError;
  },
};
