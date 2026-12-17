---
name: verify
description: Run the SQL baseline tool of semantic-lab end to end, with a real Ollama model or a scripted one, to see a change to the tool or the scorer working at its command line.
---

# Verifying the SQL baseline tool

The surface is the command line of `tests/support/sql_baseline.py`. It needs Docker Desktop
running, a seeded test stack, and Ollama or a stand-in for it. These commands worked on
2026-12-15.

```bash
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env up -d
uv run --env-file tests/stack.env python -m semantic_lab.commands.seed
uv run --env-file tests/stack.env python -m tests.support.sql_baseline --reply fenced --out NEW.jsonl qwen2.5-coder:3b
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env down -v
```

The real run takes about 80 seconds. At temperature 0 `qwen2.5-coder:3b` writes the same 24
queries as `questions/baseline/2026-12-09-fenced.jsonl`, so compare the new file with that one
line by line: `sql`, `outcome`, `rows` and `detail` should all be equal.

## A scripted model

A real model cannot be made to write a chosen query. To reach one code path, put a small HTTP
server in front of the tool:

- `uv` lets the environment win over `--env-file`, so
  `SEMANTIC_LAB_OLLAMA_URL=http://127.0.0.1:PORT` before the command points the tool at it.
- `POST /api/chat` answers `{"message": {"content": "```sql\nQUERY\n```"}}`. With
  `--reply json` the request has a `format` key and the content is `{"sql": "QUERY"}`.
- `POST /api/generate` is the unload of the model before. Answer 200, or 500 to see
  `not unloaded`.
- The question's text is in the last message, so the server can pick a query for each
  question. The first request for each model is a warm-up that holds no question.
- A 404 from `/api/chat` is what Ollama gives for a model it does not have.

## Flows worth driving

- The reference SQL of `questions/dev.toml` as the reply, in both reply forms: 8 of 8.
- `select 1; commit; create table mine (n integer)`, `select lo_create(0)`, an infinite
  numeric, `10::numeric ^ 5000`, 300 rows of 400,000 characters, a cross join of `order_line`
  with itself, a reply with half a surrogate pair, `select pg_terminate_backend(pg_backend_pid())`.
- Afterwards ask Postgres that `to_regclass('mine')` is null and that no session is left.
- Bad arguments, no settings (`env -i PATH="$PATH" HOME="$HOME" uv run ...`), an `--out` that
  exists, a model named twice, Postgres stopped with `docker stop semantic-lab-test-postgres-1`.
- An interrupt in the middle of a run, an answer that is the JSON text `[1, 2]`, and a model
  Ollama does not have: afterwards `curl http://127.0.0.1:11434/api/ps` should list no model.

## Gotchas

- The system `python3` has no `tomllib`. Run helper scripts with `uv run python`.
- A run that wrote at least one line leaves its `--out` file, and the next run with the same
  name is refused. Give every run a new name.
- A background job of a script shell ignores SIGINT. To test an interrupt, start the tool with
  `subprocess.Popen` and reset the signal in `preexec_fn`.
- Only one test stack can run on the machine, so no `uv run pytest -m db` at the same time.
