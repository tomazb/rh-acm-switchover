# Migration Guide: Bash Scripts → Python E2E Orchestrator

The bash scripts `quick_start_e2e.sh`, `e2e_test_orchestrator.sh` and `phase_monitor.sh` were removed in 2.0.
This guide maps each old invocation to the Python-based E2E testing framework that replaces it.

**No real-time resource monitor in 2.0.** The pytest E2E workflow records cycle, phase and
failure-injection metrics in `metrics/metrics.jsonl`, but it does not start `ResourceMonitor` or
`MonitoringContext`: no background resource monitor runs and no alerts are raised while a
switchover runs (the switchover itself still waits on activation Restores, and between full-method
cycles the E2E orchestrator waits for backup stability). The removed `phase_monitor.sh` poller has
no replacement in 2.0. Wiring the monitor into the pytest workflow is tracked in
[#610](https://github.com/tomazb/rh-acm-switchover/issues/610).

## Why Migrate?

The Python E2E orchestrator provides:

- **Soak testing controls**: Time limits (`--e2e-run-hours`), max failures (`--e2e-max-failures`)
- **JSONL metrics**: Cycle, phase and failure-injection events (no resource polling in 2.0, see #610)
- **Better error handling**: Transient error detection, structured logging
- **Native integration**: Direct access to Kubernetes/ACM APIs without shell wrappers
- **CI/CD friendly**: pytest integration with standard exit codes and reports

## Migration Table

| Removed Bash Command | Python Equivalent | Notes |
|--------------|-------------------|-------|
| `./quick_start_e2e.sh --cycles 5` | `pytest -m e2e tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_multi_cycle_switchover --e2e-cycles 5` | Single switchover cycles |
| `./e2e_test_orchestrator.sh --cycles 10` | `pytest -m e2e tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_multi_cycle_switchover --e2e-cycles 10` | Multiple cycles |
| `./phase_monitor.sh --primary mgmt1 --secondary mgmt2` | None in 2.0 | No resource poller runs; tracked in #610 |
| Manual cycle with bash | `pytest -m e2e tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_single_switchover_cycle` | More control |

## Quick Examples

### Basic Single Cycle Test

**Before (bash, removed in 2.0):**
```bash
./quick_start_e2e.sh --cycles 1 --primary mgmt1 --secondary mgmt2
```

**After (pytest):**
```bash
pytest -m e2e tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_single_switchover_cycle \
  --primary-context mgmt1 \
  --secondary-context mgmt2 \
  --e2e-cycles 1 \
  --e2e-output-dir ./e2e-results
```

### Multi-Cycle Soak Test

**Before (bash, removed in 2.0):**
```bash
CYCLES=20 ./e2e_test_orchestrator.sh
```

**After (pytest with soak controls):**
```bash
pytest -m e2e tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_multi_cycle_switchover \
  --primary-context mgmt1 \
  --secondary-context mgmt2 \
  --e2e-cycles 20 \
  --e2e-run-hours 4 \
  --e2e-max-failures 3 \
  --e2e-output-dir ./e2e-soak-test
```

### Offline Test (CI)

**Before (bash, removed in 2.0):**
```bash
./quick_start_e2e.sh --dry-run --cycles 1
```

**After (pytest):**
```bash
pytest -m "not e2e" tests/e2e/
```

These tests check the harness with fakes and contact no cluster. With `--e2e-dry-run`, the live
tests (`-m e2e`) are all skipped.

### Interrupted runs

Live pytest switchover tests require a fresh run. They reject `--e2e-resume` before connecting to either hub. [Issue #538](https://github.com/tomazb/rh-acm-switchover/issues/538) tracks checkpoint reuse.

### Monitoring Only

**Before (bash, removed in 2.0):**
```bash
./phase_monitor.sh --primary mgmt1 --secondary mgmt2 --phase monitoring
```

**After:** no equivalent in 2.0. The pytest workflow does not poll cluster resources, and there is
no supported standalone monitor command. See
[#610](https://github.com/tomazb/rh-acm-switchover/issues/610).

## Environment Variables

Most bash environment variables map directly to pytest CLI options:

| Bash Variable | Pytest Option | Example |
|---------------|---------------|---------|
| `PRIMARY_CONTEXT` | `--primary-context` | `--primary-context mgmt1` |
| `SECONDARY_CONTEXT` | `--secondary-context` | `--secondary-context mgmt2` |
| `CYCLES` | `--e2e-cycles` | `--e2e-cycles 5` |
| `OUTPUT_DIR` | `--e2e-output-dir` | `--e2e-output-dir ./results` |
| N/A (new) | `--e2e-run-hours` | `--e2e-run-hours 4` |
| N/A (new) | `--e2e-max-failures` | `--e2e-max-failures 3` |
| N/A (new) | `--e2e-dry-run` | `--e2e-dry-run` |

## Programmatic Usage

If you were calling bash scripts from other scripts, use the Python API:

**Before (bash, removed in 2.0):**
```bash
#!/bin/bash
source tests/e2e/e2e_test_orchestrator.sh
run_cycles 5
```

**After (Python):**
```python
from tests.e2e.orchestrator import E2EOrchestrator, RunConfig

config = RunConfig(
    primary_context="mgmt1",
    secondary_context="mgmt2",
    cycles=5,
    run_hours=2.0,
    max_failures=2
)

orchestrator = E2EOrchestrator(config)
result = orchestrator.run_all_cycles()  # contacts both hubs

print(f"Success rate: {result.success_rate:.1f}%")
```

## CI/CD Integration

### GitHub Actions

**Before (bash in workflow, removed in 2.0):**
```yaml
- name: Run E2E Tests
  run: |
    cd tests/e2e
    ./quick_start_e2e.sh --cycles 3
```

**After (pytest in workflow):**
```yaml
- name: Run offline E2E harness checks
  run: |
    pytest -m "not e2e" tests/e2e/ \
      --junitxml=junit.xml
      
- name: Upload test results
  uses: actions/upload-artifact@v4
  with:
    name: e2e-test-results
    path: junit.xml
```

### Jenkins

**Before (removed in 2.0):**
```groovy
sh './tests/e2e/quick_start_e2e.sh --cycles 5'
```

**After:**
```groovy
sh '''
  pytest -m e2e tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_multi_cycle_switchover \
    --e2e-cycles 5 \
    --junitxml=results.xml
'''
junit 'results.xml'
```

## Metrics and Artifacts

### Bash Script Output (removed in 2.0)

The bash scripts created:
- `monitoring-TIMESTAMP/metrics.csv`
- `e2e-results-TIMESTAMP/e2e-orchestrator.log`
- Manual analysis required

### Python Orchestrator Output

Python orchestrator creates per cycle:
```
e2e-output/
├── .resume_state.json           # Resume state (if enabled)
├── run_TIMESTAMP_<id>/
│   ├── cycle_001/
│   │   ├── manifest.json        # Full cycle metadata
│   │   ├── primary_state.json   # Primary hub state
│   │   ├── secondary_state.json # Secondary hub state
│   │   └── timing.json          # Phase timings
│   ├── cycle_002/
│   │   └── ...
│   ├── metrics/
│   │   └── metrics.jsonl        # Streaming metrics (JSONL)
│   └── summary.csv              # Overall summary
```

JSONL metrics can be analyzed with:
```bash
# Count events by type
jq -r .metric_type metrics.jsonl | sort | uniq -c

# Extract cycle durations
jq -r 'select(.metric_type=="cycle_end") | .duration_seconds' metrics.jsonl

# Find failures
jq 'select(.success==false)' metrics.jsonl
```

## Monitoring Differences

### Bash Monitoring (removed in 2.0)

- `phase_monitor.sh` polled both hubs in a background process during each switchover
- CSV metrics output
- Alerts from the poller

### Python E2E Workflow in 2.0

- JSONL metrics for cycle, phase and failure-injection events
- No background resource polling and no alerts during a run
- `ResourceMonitor` and `MonitoringContext` exist in `tests/e2e/monitoring.py` but are not
  started by the pytest workflow; wiring them in is tracked in
  [#610](https://github.com/tomazb/rh-acm-switchover/issues/610)

## Troubleshooting

### "Can't find bash script"

The bash scripts were removed in 2.0. Use the pytest commands in this guide instead.

### "Missing metrics.jsonl"

JSONL metrics are only created by the Python orchestrator. The removed bash scripts wrote CSV.

### "Monitoring not running"

Expected in 2.0: the pytest workflow runs no resource monitor (see #610). Use the cycle and
phase records in `metrics/metrics.jsonl` and the per-cycle state files.

## Timeline

| Version | Status |
|---------|--------|
| 1.x | Bash scripts deprecated but functional |
| 2.0 | Bash scripts removed, pytest only |

## Getting Help

- **Documentation**: See `tests/e2e/README.md`
- **Examples**: Run `pytest -m e2e tests/e2e/ --help`
- **API Reference**: See `tests/e2e/orchestrator.py` docstrings
- **Issues**: Check existing test files in `tests/e2e/test_*.py`

## Summary

✅ **DO**: Use `pytest -m e2e tests/e2e/` for all E2E testing  
✅ **DO**: Use Python API for programmatic access  
❌ **DON'T**: Look for the bash scripts - they were removed in 2.0  
❌ **DON'T**: Expect resource polling or alerts during a run - none in 2.0 (#610)  
