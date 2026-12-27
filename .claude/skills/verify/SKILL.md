---
name: verify
description: Run the commands of semantic-lab (ask, seed, graph, smoke, ontology) or its SQL baseline tool end to end, with a real Ollama model or a scripted one, to see a change working at its command line.
---

# Verifying the SQL baseline tool

The surface is the command line of `tests/support/sql_baseline.py`. It needs Docker Desktop
running, a seeded test stack, and Ollama or a stand-in for it. The tool asks Ollama through
`agent.ollama.chat` and reads through `agent.tools.sql.read`, connected as the read-only role of
`SEMANTIC_LAB_POSTGRES_READER_DSN`, which the seed command makes. The role is no superuser: it reads
the 17 tables and is refused `pg_authid` and `pg_read_file`. These commands worked on 2026-12-19, after the tool moved
onto the agent's pieces.

```bash
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env up -d
uv run --env-file tests/stack.env python -m semantic_lab.commands.seed
uv run --env-file tests/stack.env python -m tests.support.sql_baseline --reply fenced --out NEW.jsonl qwen2.5-coder:3b
docker compose -p semantic-lab-test -f compose.yaml --env-file tests/stack.env down -v
```

On 2026-12-15 the real run took about 80 seconds, and at temperature 0 `qwen2.5-coder:3b`
wrote the same 24 queries as `questions/baseline/2026-12-09-fenced.jsonl`: `sql`, `outcome`,
`rows` and `detail` were all equal, line by line. On 2026-12-19, through the agent's pieces, 21
of those 24 had the same `sql` and `outcome`, and the 3 of `metric-organic-lots-2025` differed in
`sql` only because the question's text changed on 2026-12-17. The tool now asks the 18 development
questions, so a new file holds 54 lines and takes longer. That baseline file holds only the 8
questions of its day, so match each line to the baseline's by question id and seed.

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

- The reference SQL of `questions/dev.toml` as the reply, in both reply forms. Each of the 18
  questions should come out right. It was last run by hand on 2026-12-15, when the file held 8
  questions and the result was 8 of 8. `tests/support/test_sql_baseline_db.py` holds the judging
  of every development question's reference SQL.
- `select 1; commit; create table mine (n integer)`, `select lo_create(0)`, an infinite
  numeric, `10::numeric ^ 5000`, 300 rows of 400,000 characters, a cross join of `order_line`
  with itself, a reply with half a surrogate pair, `select pg_terminate_backend(pg_backend_pid())`.
- Afterwards ask Postgres that `to_regclass('mine')` is null and that no session is left.
- Bad arguments, no settings (`env -i PATH="$PATH" HOME="$HOME" uv run ...`), an `--out` that
  exists, a model named twice, Postgres stopped with `docker stop semantic-lab-test-postgres-1`.
- An interrupt in the middle of a run, an answer that is the JSON text `[1, 2]`, and a model
  Ollama does not have: afterwards `curl http://127.0.0.1:11434/api/ps` should list no model.

## The lab's commands

`docs/superpowers/specs/commands.md` says what each command prints and how it exits. Drive them
on the test stack. `up -d` returns before Neo4j and Cube answer, so repeat `smoke --no-model`
until it prints three `ok` lines.

```bash
uv run --env-file tests/stack.env python -m semantic_lab.commands.smoke --no-model
uv run --env-file tests/stack.env python -m semantic_lab.commands.seed
uv run --env-file tests/stack.env python -m semantic_lab.commands.graph
uv run --env-file tests/stack.env python -m semantic_lab.commands.questions
uv run python -m semantic_lab.commands.ontology
SEMANTIC_LAB_OLLAMA_URL=http://127.0.0.1:PORT uv run --env-file tests/stack.env \
  python -m semantic_lab.commands.ask --profile sql "How many lots are there?"
```

On 2026-12-27 `smoke`, `seed`, `graph`, `ontology` and `ask` exited 0. `questions` has not been
seen to pass from this skill: the runs of that day shared the stack with another checkout.

For `ask`, leave the variable out to use a real model. A scripted one answers `POST /api/chat`
with `{"message": {"content": CALL}}`, where `CALL` is a JSON text such as
`{"tool": "sql_query", "arguments": {"sql": "select count(*) from lot"}}`. When the last message
starts with `Result of `, answer with `final_answer` and the arguments
`{"rows": [[1]], "explanation": "scripted"}`. The run then prints two call lines,
`answered in 2 steps` and the path of its trace.

## Gotchas

- The system `python3` has no `tomllib`. Run helper scripts with `uv run python`.
- A run that wrote at least one line leaves its `--out` file, and the next run with the same
  name is refused. Give every run a new name.
- A background job of a script shell ignores SIGINT. To test an interrupt, start the tool with
  `subprocess.Popen` and reset the signal in `preexec_fn`.
- Only one test stack can run on the machine, so no `uv run pytest -m db` at the same time.
  Another checkout can take it over in the middle of a run. Before `up` and before `down -v`, check
  that no `semantic-lab-test` container belongs to another folder:
  `docker ps -a --filter label=com.docker.compose.project=semantic-lab-test --format '{{.Names}} {{.Label "com.docker.compose.project.working_dir"}}'`.
