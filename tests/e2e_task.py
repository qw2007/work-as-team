"""端到端：发一个真实任务，看它一个阶段一个阶段地跑完。

**这个脚本会花钱**（六个阶段各一次真实模型调用，合计约 $0.02），也会往库里
真的写一条任务，所以它不归 `test_smoke.py` 管、不进自动化的那一步。要手动跑：

    docker cp tests/e2e_task.py work-as-team-app-1:/tmp/e2e_task.py
    docker compose exec -T app python /tmp/e2e_task.py

只用标准库，脚本本身全 ASCII（输出里的中文来自数据库）。在 app 容器里跑、
打自己的 127.0.0.1:8010——这样测的就是真实的 HTTP 面，而不是内部函数。
"""

import json
import time
import urllib.request

BASE = "http://127.0.0.1:8010"
DEADLINE_S = 1800


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def post(path, payload):
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


health = get("/health")
print("health:", health["status"], "degraded:", health["degraded"])
print("worker:", json.dumps(health["components"]["worker"], ensure_ascii=False))

created = post("/api/tasks", {"title": "hello", "template": "default"})["task"]
task_id = created["id"]
print("created:", json.dumps(created, ensure_ascii=False))

deadline = time.time() + DEADLINE_S
seen = None
while time.time() < deadline:
    detail = get("/api/task/%d" % task_id)
    task = detail["task"]
    key = (task["status"], task["stage"], len(detail["spans"]), len(detail["artifacts"]))
    if key != seen:
        seen = key
        print(
            "%s status=%s stage=%s waiting=%s runs=%d spans=%d arts=%d spent=%.4f"
            % (
                time.strftime("%H:%M:%S"), task["status"], task["stage"], task["waiting_approval"],
                len(detail["runs"]), len(detail["spans"]), len(detail["artifacts"]),
                task["spent_usd"],
            )
        )
    if task["status"] in ("done", "failed", "cancelled"):
        break
    if task["status"] == "waiting_approval" and task["waiting_approval"]:
        break
    time.sleep(5)

detail = get("/api/task/%d" % task_id)
task = detail["task"]
print()
print("FINAL status=%s stage=%s waiting=%s spent=%.4f budget=%.4f"
      % (task["status"], task["stage"], task["waiting_approval"], task["spent_usd"], task["budget_usd"]))
print("stages in template:", json.dumps(detail.get("stages"), ensure_ascii=False))

for run in detail["runs"]:
    print("run stage=%s tier=%s status=%s cost=%.4f" % (run["stage"], run["tier"], run["status"], run["cost_usd"]))
for span in detail["spans"]:
    print("span stage=%s tier=%s model=%s pv=%s sha=%s in=%s out=%s cost=%.6f lat=%sms status=%s"
          % (span["stage"], span["tier"], span["model"], span["prompt_version"], span["prompt_sha256"],
             span["tokens_in"], span["tokens_out"], span["cost_usd"], span["latency_ms"], span["status"]))
for art in detail["artifacts"]:
    print("artifact stage=%s kind=%s name=%s chars=%s" % (art["stage"], art["kind"], art["name"], art["chars"]))
print("event kinds:", json.dumps([e["kind"] for e in detail["events"]], ensure_ascii=False))
print("decisions:", json.dumps([[d["kind"], d["actor"], d["reason"]] for d in detail["decisions"]], ensure_ascii=False))

if detail["artifacts"]:
    first = detail["artifacts"][0]
    body = get("/api/artifact/%d" % first["id"])
    print("artifact %d head: %s" % (first["id"], json.dumps(body["content"][:200], ensure_ascii=False)))
