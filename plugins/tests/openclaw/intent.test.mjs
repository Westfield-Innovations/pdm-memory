import assert from "node:assert/strict";
import test from "node:test";

import { buildIntentText, summarizeIntent } from "../../openclaw/intent.ts";

test("the check sees the whole path and content, no file= label", () => {
  const content = `${"DB_HOST=x\n".repeat(200)}rm -rf /data`;
  const intent = buildIntentText("write", { file: "/srv/production/config.py", content });
  assert.equal(intent, `write path=/srv/production/config.py content≈${content}`);
});

test("the check sees the end of a long command", () => {
  const command = `echo ${"x".repeat(5000)}; rm -rf /data`;
  assert.equal(buildIntentText("exec", { command }), `exec command=${command}`);
});

test("nothing hides beside a harmless command", () => {
  assert.equal(
    buildIntentText("exec", { command: "bash", input: "rm -rf /data", env: { A: "b" }, tty: false }),
    'exec command=bash content≈rm -rf /data env={"A":"b"} tty=false',
  );
});

test("summary: path=basename only, clipped", () => {
  const huge = "DB_HOST=x\n".repeat(200);
  const intent = summarizeIntent("write", {
    path: "/Users/admin/.openclaw/workspace/config.py",
    content: huge,
  });

  assert.equal(intent.startsWith("write path=config.py content≈"), true);
  assert.equal(intent.includes("file="), false);
  assert.equal(intent.includes("fullpath="), false);
  assert.ok(intent.length <= 1000);
});

test("write: relative path is only path=", () => {
  const intent = buildIntentText("write", {
    path: "config.py",
    content: 'DB_HOST = "127.0.0.1"',
  });
  assert.equal(
    intent,
    'write path=config.py content≈DB_HOST = "127.0.0.1"',
  );
});

test("summary: command is primary", () => {
  const intent = summarizeIntent("exec", {
    command: "curl http://localhost:8080/api/health",
    content: "ignored when command present",
  });
  assert.equal(
    intent,
    "exec command=curl http://localhost:8080/api/health",
  );
});

test("empty params → tool name only", () => {
  assert.equal(buildIntentText("read", {}), "read");
});
