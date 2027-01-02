"""V6 orchestration with the reviewed metadata/form-provenance builderV7."""
from __future__ import annotations
import argparse
import sys
sys.dont_write_bytecode = True
import run_peer_specimen_unattended_v6 as previous

original = previous.original
STANDARD_MODULE = "tune_peer_models_v6"
BUILDER_MODULE = "build_peer_models_v7"
NATIVE_MODULE = "tune_peer_native_routes_v4"
ALLOWED_STANDARD = set(previous.ALLOWED_STANDARD)
ALLOWED_BUILDER = set(previous.ALLOWED_BUILDER) | {BUILDER_MODULE}
ALLOWED_NATIVE = set(previous.ALLOWED_NATIVE)
previous.previous.ALLOWED_BUILDER.update(ALLOWED_BUILDER)
normalize = previous.normalize
recover_completed = previous.recover_completed


def configure(standard=STANDARD_MODULE, builder=BUILDER_MODULE, native=NATIVE_MODULE):
    previous.configure(standard, builder, native)


configure()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--tuner-module", "--standard-module", dest="standard", choices=sorted(ALLOWED_STANDARD), default=STANDARD_MODULE)
    parser.add_argument("--model-builder-module", dest="builder", choices=sorted(ALLOWED_BUILDER), default=BUILDER_MODULE)
    parser.add_argument("--native-router", "--native-module", dest="native", choices=sorted(ALLOWED_NATIVE), default=NATIVE_MODULE)
    options, remaining = parser.parse_known_args()
    configure(options.standard, options.builder, options.native)
    sys.argv = [sys.argv[0], *remaining]
    original.main()
