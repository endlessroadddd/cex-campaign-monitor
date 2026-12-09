"""Persist notification receipts in a single versioned file on a GitHub branch."""
import base64
import json
import os
import subprocess

BRANCH = "digest-state"
FILE = "digest-state.json"


def github(path, method="GET", body=None, missing_ok=False):
    repo = os.environ["GITHUB_REPOSITORY"]
    args = ["gh", "api", "--method", method, f"repos/{repo}/{path}"]
    if body is not None:
        args += ["--input", "-"]
    result = subprocess.run(args, input=json.dumps(body).encode() if body is not None else None,
                            capture_output=True, check=False)
    if result.returncode:
        if missing_ok and b"HTTP 404" in result.stderr:
            return None
        raise RuntimeError(f"GitHub 日报状态请求失败（{method}）")
    return json.loads(result.stdout) if result.stdout else {}


class DeliveryState:
    def __init__(self):
        self.sha = None
        self.data = {"days": {}, "watermarks": {}, "unresolved": []}
        if not os.environ.get("GITHUB_REPOSITORY"):
            return
        result = github(f"contents/{FILE}?ref={BRANCH}", missing_ok=True)
        if result:
            self.data = json.loads(base64.b64decode(result["content"]))
            self.sha = result["sha"]

    def save(self):
        if not self.sha and not github(f"git/ref/heads/{BRANCH}", missing_ok=True):
            try:
                github("git/refs", "POST", {"ref": f"refs/heads/{BRANCH}",
                                            "sha": os.environ["GITHUB_SHA"]})
            except RuntimeError:
                if not github(f"git/ref/heads/{BRANCH}", missing_ok=True):
                    raise
        data = json.dumps(self.data, ensure_ascii=False, separators=(",", ":")).encode()
        body = {"branch": BRANCH, "message": "Update campaign delivery receipts",
                "content": base64.b64encode(data).decode()}
        if self.sha:
            body["sha"] = self.sha
        result = github(f"contents/{FILE}", "PUT", body)
        self.sha = result["content"]["sha"]

    def legacy_sent(self, day):
        return bool(github(f"git/ref/tags/lark-digest-{day}", missing_ok=True))

    def reserved_keys(self):
        return {key for receipt in self.data["days"].values()
                if receipt["status"] in ("pending", "delivered") for key in receipt.get("keys", ())}
