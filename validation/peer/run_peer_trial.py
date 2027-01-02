"""Run one new OpenCivil trial with all outputs/logs confined to its trials folder."""
import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

sys.dont_write_bytecode = True
PEER = Path(__file__).resolve().parent
REPOSITORY = PEER.parents[1]
sys.path.insert(0, str(REPOSITORY))
sys.path.insert(0, str(REPOSITORY / "core" / "solver" / "linear_static"))


def run(model_path):
    model_path = Path(model_path).resolve()
    if not model_path.is_relative_to(PEER) or model_path.parent.name != "trials":
        raise ValueError("Only validation/peer specimen model/trials files may be analyzed")
    output_path = model_path.with_name(model_path.stem + "_Cyclic_results.json")
    history_path = model_path.with_name(model_path.stem + "_Cyclic_history.csv")
    log_path = model_path.with_name(model_path.stem + "_solver.log")
    metrics_path = model_path.with_name(model_path.stem + "_metrics.json")
    for path in (output_path, history_path, log_path, metrics_path):
        if path.exists():
            raise FileExistsError("Existing output preserved: " + str(path))
    started = time.monotonic()
    metrics = {"model": model_path.name, "complete": False}
    with log_path.open("x", encoding="utf-8", buffering=1) as log:
        # Redirect Python and native OpenSees output inside Python, never in shell.
        stdout_fd, stderr_fd = os.dup(1), os.dup(2)
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
        try:
            from core.opensees_port.OS_OP import run_opensees_nonlinear_static
            from peer_metrics import compare
            data = json.loads(model_path.read_text(encoding="utf-8"))
            def progress(message, percent):
                log.write(str(message) + "\n")
            run_opensees_nonlinear_static(data, str(output_path), "Cyclic", progress_callback=progress)
            result = json.loads(output_path.read_text(encoding="utf-8"))
            curve = data["reference_curves"][0]
            raw_u = curve["raw_x"]
            raw_f = curve["raw_y"]
            validation = data["peer_validation"]
            length = data["nodes"][1]["z"]
            metrics.update(compare([x * 1e-3 for x in raw_u], [f * 1e3 for f in raw_f], result, validation["p_delta_source"], length))
            metrics["complete"] = True
        except Exception as exc:
            metrics["reason"] = type(exc).__name__ + ": " + str(exc)
            traceback.print_exc(file=log)
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(stdout_fd, 1)
            os.dup2(stderr_fd, 2)
            os.close(stdout_fd)
            os.close(stderr_fd)
    metrics["elapsed_seconds"] = time.monotonic() - started
    with metrics_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(metrics, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps(metrics), flush=True)
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    run(args.model)
