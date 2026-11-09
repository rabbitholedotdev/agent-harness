#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export UV_CACHE_DIR="$PWD/.uv-cache"
export PYTHONPATH="$PWD/python"
cargo build --offline --locked
work_dir=$(mktemp -d "${TMPDIR:-/tmp}/agent-harness-demo.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT HUP INT TERM
uv run --offline --frozen python scripts/eval.py --cases fixtures/workloads.jsonl --fixtures fixtures/http.json --python-command 'env PYTHONPATH=python .venv/bin/python -m agent_harness.cli' --rust-command target/debug/agent-harness --out "$work_dir/eval" > "$work_dir/eval.log"
python3 - "$work_dir" <<'PY'
import json, os, pathlib, sqlite3, subprocess, sys, time
p = pathlib.Path(sys.argv[1])
report = json.loads((p/'eval/report.json').read_text())
assert report['success'] and report['parity']['match']
print('Both fixture runs passed policy evaluation; normalized trajectories match.')
for source, name in [('workloads','cases'), ('evals','evals'), ('memory','memory')]:
    rows = [line for line in pathlib.Path(f'fixtures/{source}.jsonl').read_text().splitlines() if json.loads(line)['case_id'] == 'recovery_injection']
    (p/name).write_text('\n'.join(rows)+'\n')
cli = ['target/debug/agent-harness']
env = dict(os.environ, AGENT_HARNESS_FAULT='after_handler_before_observation_commit', AGENT_HARNESS_LEASE_TTL_MS='100')
run = subprocess.run(cli+['run','--cases',str(p/'cases'),'--evals',str(p/'evals'),'--memory',str(p/'memory'),'--fixtures','fixtures/http.json','--db',str(p/'state.db'),'--output',str(p/'trajectory')], env=env, capture_output=True, text=True)
assert run.returncode == 86, run.stderr
identity = json.loads(run.stdout); print('Injected crash after handler, before observation commit.')
with sqlite3.connect(p/'state.db') as db:
    expiry = db.execute('select lease_expires_at from runs').fetchone()[0]
time.sleep(max(0, expiry/1000-time.time()) + .1)
env = dict(os.environ, AGENT_HARNESS_LEASE_TTL_MS='30000')
resume = subprocess.run(cli+['resume','--db',str(p/'state.db'),'--run-id',identity['run_id']], env=env, capture_output=True, text=True)
assert resume.returncode != 0 and 'UNKNOWN_EXTERNAL_EFFECT' in resume.stderr, resume.stderr
lease = json.loads(resume.stdout)['lease_id']; print('Resume: UNKNOWN_EXTERNAL_EFFECT; operator resolution required.')
case = json.loads((p/'cases').read_text()); action = case['actions'][0]
route = next(r for r in json.loads(pathlib.Path('fixtures/http.json').read_text())['routes'] if all(r[k] == action[k] for k in ('method','path','body')))
(p/'observation').write_text(json.dumps({'status':route['status'],'response_body':route['response_body']}))
resolved = subprocess.run(cli+['resolve','--db',str(p/'state.db'),'--run-id',identity['run_id'],'--lease-id',lease,'--step','0','--decision','record-observation','--observation',str(p/'observation')], env=env, capture_output=True, text=True)
assert resolved.returncode == 0, resolved.stderr
with sqlite3.connect(p/'state.db') as db:
    status = db.execute('select status from runs').fetchone()[0]
    count = db.execute("select count(*) from events where step_no=0 and event_type='observation'").fetchone()[0]
assert status == 'completed' and count == 1, (status, count)
print('Resolution recorded; run completed with one observation.')
print('Temporary databases and outputs are removed on exit; remove your own databases when finished.')
PY
