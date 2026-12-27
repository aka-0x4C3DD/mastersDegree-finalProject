#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Single-command bootstrap, update, verify, and safe uninstall helper for ClinicalGPT.
#
# Usage:
#   bash scripts/bootstrap.sh [--mode dev|runtime|wheel|mock] [--extras csv] [--prefix dir]
#                             [--wheel path] [--init-env] [--update] [--uninstall]
#                             [--clean-caches] [--verify] [--dry-run] [-h|--help]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

MODE="dev"
EXTRAS=""
PREFIX=""
PREFIX_SET="false"
WHEEL_PATH=""
INIT_ENV="false"
UPDATE="false"
UNINSTALL="false"
CLEAN_CACHES="false"
VERIFY="false"
DRY_RUN="false"

usage() {
  cat <<'EOF'
Usage: scripts/bootstrap.sh [OPTIONS]

Options:
  --mode <dev|runtime|wheel|mock>  Install profile (default: dev)
  --extras <csv>                   Comma-separated optional extras (e.g. local-torch,office,browser)
  --prefix <dir>                   Target virtualenv directory (default: .venv-dist for wheel, .venv otherwise)
  --wheel <path>                   Explicit .whl path for --mode wheel
  --init-env                       Copy .env.example to .env only if .env is absent
  --update                         Re-sync locked dependencies or reinstall updated wheel
  --uninstall                      Remove the managed virtualenv prefix (never deletes .env, data/, or HF cache)
  --clean-caches                   Allow --uninstall to clean project-local caches for non-default prefixes
  --verify                         Run clinicalgpt doctor --no-check-endpoints and mock smoke check
  --dry-run                        Print planned commands without modifying files or environments
  -h, --help                       Show this help message and exit
EOF
}

die() {
  echo "ERROR: $*" >&2
  exit 2
}

abs_path() {
  local raw="$1"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).resolve(strict=False))' "$raw"
  elif [[ "$raw" = /* ]]; then
    printf '%s\n' "$raw"
  else
    printf '%s/%s\n' "$(pwd -P)" "$raw"
  fi
}

run_cmd() {
  if [[ "$DRY_RUN" == "true" ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

require_value() {
  local flag="$1"
  local remaining="$2"
  if [[ "$remaining" -lt 2 ]]; then
    die "Option $flag requires an argument"
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      require_value "$1" "$#"
      MODE="$2"
      shift 2
      ;;
    --extras)
      require_value "$1" "$#"
      EXTRAS="$2"
      shift 2
      ;;
    --prefix)
      require_value "$1" "$#"
      PREFIX="$2"
      PREFIX_SET="true"
      shift 2
      ;;
    --wheel)
      require_value "$1" "$#"
      WHEEL_PATH="$2"
      shift 2
      ;;
    --init-env)
      INIT_ENV="true"
      shift
      ;;
    --update)
      UPDATE="true"
      shift
      ;;
    --uninstall)
      UNINSTALL="true"
      shift
      ;;
    --clean-caches)
      CLEAN_CACHES="true"
      shift
      ;;
    --verify)
      VERIFY="true"
      shift
      ;;
    --dry-run)
      DRY_RUN="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown option: $1 (use --help for usage)"
      ;;
  esac
done

case "$MODE" in
  dev|runtime|wheel|mock) ;;
  *)
    die "Invalid --mode: $MODE (expected dev, runtime, wheel, or mock)"
    ;;
esac

if [[ "$PREFIX_SET" == "false" ]]; then
  if [[ "$MODE" == "wheel" ]]; then
    PREFIX="${REPO_ROOT}/.venv-dist"
  else
    PREFIX="${REPO_ROOT}/.venv"
  fi
fi

REPO_ROOT_ABS="$(abs_path "$REPO_ROOT")"
PREFIX_ABS="$(abs_path "$PREFIX")"

parse_extras_array() {
  local csv="$1"
  local item
  PARSED_EXTRAS=()
  if [[ -z "$csv" ]]; then
    return 0
  fi
  IFS=',' read -r -a raw_items <<< "$csv"
  for item in "${raw_items[@]}"; do
    item="${item#"${item%%[![:space:]]*}"}"
    item="${item%"${item##*[![:space:]]}"}"
    if [[ -z "$item" ]]; then
      continue
    fi
    if [[ ! "$item" =~ ^[A-Za-z0-9_-]+$ ]]; then
      die "Invalid extra name: '$item'"
    fi
    PARSED_EXTRAS+=("$item")
  done
}

find_wheel_file() {
  local candidate
  local -a matches=()
  if [[ -n "$WHEEL_PATH" ]]; then
    if [[ ! -f "$WHEEL_PATH" ]]; then
      echo "ERROR: Specified wheel file not found: $WHEEL_PATH" >&2
      return 1
    fi
    abs_path "$WHEEL_PATH"
    return 0
  fi

  shopt -s nullglob
  for candidate in \
    "dist/release"/clinicalgpt-*.whl \
    "dist"/clinicalgpt-*.whl \
    "${REPO_ROOT_ABS}/dist/release"/clinicalgpt-*.whl \
    "${REPO_ROOT_ABS}/dist"/clinicalgpt-*.whl; do
    if [[ -f "$candidate" ]]; then
      matches+=("$candidate")
    fi
  done
  shopt -u nullglob

  if [[ "${#matches[@]}" -eq 0 ]]; then
    return 1
  fi
  abs_path "${matches[0]}"
}

do_uninstall() {
  if [[ -z "$PREFIX_ABS" || "$PREFIX_ABS" == "/" || "$PREFIX_ABS" == "$HOME" || "$PREFIX_ABS" == "$REPO_ROOT_ABS" ]]; then
    die "Refusing unsafe --uninstall prefix: $PREFIX_ABS"
  fi

  local default_dev_venv="${REPO_ROOT_ABS}/.venv"
  if [[ "$PREFIX_ABS" == "$default_dev_venv" || "$CLEAN_CACHES" == "true" ]]; then
    if [[ -x "${PREFIX_ABS}/bin/clinicalgpt" ]]; then
      run_cmd "${PREFIX_ABS}/bin/clinicalgpt" clean --root "$REPO_ROOT_ABS" --no-dry-run
    fi
  fi

  if [[ -e "$PREFIX_ABS" || "$DRY_RUN" == "true" ]]; then
    run_cmd rm -rf "$PREFIX_ABS"
  else
    echo "INFO: Prefix does not exist; nothing to remove ($PREFIX_ABS)."
  fi
}

do_uv_sync() {
  if ! command -v uv >/dev/null 2>&1; then
    echo "ERROR: uv is required for --mode $MODE; install uv or use --mode wheel." >&2
    exit 1
  fi

  local -a cmd=(uv sync --frozen)
  if [[ "$MODE" == "dev" ]]; then
    cmd+=(--extra dev)
  else
    cmd+=(--no-dev)
  fi

  local extra_name
  for extra_name in "${PARSED_EXTRAS[@]}"; do
    if [[ "$MODE" == "dev" && "$extra_name" == "dev" ]]; then
      continue
    fi
    cmd+=(--extra "$extra_name")
  done

  if [[ "$UPDATE" == "true" ]]; then
    cmd+=(--reinstall-package clinicalgpt)
  fi

  export UV_PROJECT_ENVIRONMENT="$PREFIX_ABS"
  if [[ "$DRY_RUN" == "true" ]]; then
    printf '[dry-run] UV_PROJECT_ENVIRONMENT=%q' "$UV_PROJECT_ENVIRONMENT"
    printf ' %q' "${cmd[@]}"
    printf ' (cwd=%q)\n' "$REPO_ROOT_ABS"
    return 0
  fi
  (cd "$REPO_ROOT_ABS" && "${cmd[@]}")
}

do_wheel_install() {
  local resolved_wheel=""
  if ! resolved_wheel="$(find_wheel_file)"; then
    if [[ "$DRY_RUN" == "true" && -z "$WHEEL_PATH" ]]; then
      resolved_wheel="${REPO_ROOT_ABS}/dist/release/clinicalgpt-*.whl"
    else
      echo "ERROR: No clinicalgpt wheel found (searched --wheel, dist/release/clinicalgpt-*.whl, dist/clinicalgpt-*.whl)." >&2
      exit 1
    fi
  fi

  local install_spec="$resolved_wheel"
  if [[ "${#PARSED_EXTRAS[@]}" -gt 0 ]]; then
    local joined_extras
    joined_extras="$(IFS=','; echo "${PARSED_EXTRAS[*]}")"
    install_spec="${resolved_wheel}[${joined_extras}]"
  fi

  if command -v uv >/dev/null 2>&1; then
    if [[ ! -x "${PREFIX_ABS}/bin/python" ]]; then
      run_cmd uv venv "$PREFIX_ABS"
    fi
    local -a uv_cmd=(uv pip install --python "${PREFIX_ABS}/bin/python")
    if [[ "$UPDATE" == "true" ]]; then
      uv_cmd+=(--reinstall-package clinicalgpt)
    fi
    uv_cmd+=("$install_spec")
    run_cmd "${uv_cmd[@]}"
    return 0
  fi

  if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: Either uv or python3 is required for --mode wheel." >&2
    exit 1
  fi
  if [[ ! -x "${PREFIX_ABS}/bin/python" ]]; then
    run_cmd python3 -m venv "$PREFIX_ABS"
  fi
  local -a pip_cmd=("${PREFIX_ABS}/bin/pip" install)
  if [[ "$UPDATE" == "true" ]]; then
    pip_cmd+=(--upgrade --force-reinstall)
  fi
  pip_cmd+=("$install_spec")
  run_cmd "${pip_cmd[@]}"
}

do_init_env() {
  if [[ -e ".env" ]]; then
    echo "INFO: .env already exists in $(pwd -P); leaving existing file untouched."
    return 0
  fi
  if [[ ! -f ".env.example" ]]; then
    echo "ERROR: .env.example not found in $(pwd -P). Copy .env.example from the ClinicalGPT repository or release directory before running --init-env." >&2
    exit 1
  fi
  if [[ "$DRY_RUN" == "true" ]]; then
    if [[ "$MODE" == "mock" ]]; then
      echo "[dry-run] copy .env.example -> .env with CLINICALGPT_EXECUTION_MODE=mock"
    else
      echo "[dry-run] cp .env.example .env"
    fi
    return 0
  fi
  if [[ "$MODE" == "mock" ]]; then
    if grep -q '^CLINICALGPT_EXECUTION_MODE=' .env.example; then
      sed 's/^CLINICALGPT_EXECUTION_MODE=.*/CLINICALGPT_EXECUTION_MODE=mock/' .env.example > .env
    else
      cat .env.example > .env
      printf '\nCLINICALGPT_EXECUTION_MODE=mock\n' >> .env
    fi
  else
    cp .env.example .env
  fi
  chmod 600 .env
  echo "INFO: Created .env from .env.example (mode=${MODE})."
}

do_verify() {
  local cli_bin="${PREFIX_ABS}/bin/clinicalgpt"
  if [[ "$DRY_RUN" != "true" && ! -x "$cli_bin" ]]; then
    echo "ERROR: clinicalgpt executable not found at $cli_bin" >&2
    exit 1
  fi
  local -a doctor_cmd=("$cli_bin" doctor --no-check-endpoints)
  if [[ "$MODE" != "wheel" && ! -f "models.toml" && -z "${CLINICALGPT_MODELS_MANIFEST+x}" && -f "${REPO_ROOT_ABS}/models.toml" ]]; then
    doctor_cmd+=(--manifest "${REPO_ROOT_ABS}/models.toml")
  fi
  if [[ "$MODE" == "mock" ]]; then
    if [[ "$DRY_RUN" == "true" ]]; then
      printf '[dry-run] CLINICALGPT_EXECUTION_MODE=mock'
      printf ' %q' "${doctor_cmd[@]}"
      printf '\n'
    else
      CLINICALGPT_EXECUTION_MODE=mock "${doctor_cmd[@]}"
    fi
  else
    run_cmd "${doctor_cmd[@]}"
  fi
  if [[ "$DRY_RUN" == "true" ]]; then
    printf '[dry-run] CLINICALGPT_EXECUTION_MODE=mock %q smoke\n' "$cli_bin"
  else
    CLINICALGPT_EXECUTION_MODE=mock "$cli_bin" smoke
  fi
}

parse_extras_array "$EXTRAS"

if [[ "$UNINSTALL" == "true" ]]; then
  do_uninstall
  exit 0
fi

if [[ "$MODE" == "wheel" ]]; then
  do_wheel_install
else
  do_uv_sync
fi

if [[ "$INIT_ENV" == "true" ]]; then
  do_init_env
fi

if [[ "$VERIFY" == "true" ]]; then
  do_verify
fi
