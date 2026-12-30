#!/usr/bin/env bash
# Build an offline deployment bundle for the machine running this script.
#
# What it does:
#   - Compiles rust-core with maturin for the host OS/arch/Python only.
#     No --target, no universal2, no cross compilation.
#   - Copies the Python tree as source (does not build an intellect-agent wheel).
#   - Downloads third-party wheels so the target can install without a network.
#
# Output:
#   dist/offline/intellect-agent-offline-<platform>-<arch>-<abi>-<version>.tar.gz
#
# Usage:
#   ./packaging/scripts/build-offline-bundle.sh
#   ./packaging/scripts/build-offline-bundle.sh --core-only
#   ./packaging/scripts/build-offline-bundle.sh --extra cli --extra webui
#   ./packaging/scripts/build-offline-bundle.sh --python .venv/bin/python
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

log() { printf '[offline-bundle] %s\n' "$*"; }
die() { printf '[offline-bundle] ERROR: %s\n' "$*" >&2; exit 1; }

DL_VENV=""
remove_crates_mirror() {
    rm -rf "$ROOT/rust-core/.cargo"
}
cleanup() {
    remove_crates_mirror
    if [[ -n "$DL_VENV" ]]; then
        rm -rf "$DL_VENV"
    fi
}
trap cleanup EXIT

PYTHON=""
CORE_ONLY=0
EXTRA_SET=0
EXTRAS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --python) PYTHON="$2"; shift 2 ;;
        --core-only) CORE_ONLY=1; shift ;;
        --extra) EXTRAS+=("$2"); EXTRA_SET=1; shift 2 ;;
        -h|--help)
            sed -n '2,18p' "$0"
            exit 0
            ;;
        *) die "Unknown option: $1" ;;
    esac
done

if [[ -n "${CARGO_BUILD_TARGET:-}" ]]; then
    die "CARGO_BUILD_TARGET=${CARGO_BUILD_TARGET} is set. Unset it; this bundle is host-only and does not cross-compile."
fi

require_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "Missing required command: $1"
}

require_cmd cargo
require_cmd maturin
require_cmd uv
require_cmd rsync
require_cmd tar
require_cmd file

if [[ -z "$PYTHON" ]]; then
    if [[ -x "$ROOT/.venv/bin/python" ]]; then
        PYTHON="$ROOT/.venv/bin/python"
    elif [[ -x "$ROOT/venv/bin/python" ]]; then
        PYTHON="$ROOT/venv/bin/python"
    elif command -v python3.12 >/dev/null 2>&1; then
        PYTHON="$(command -v python3.12)"
    else
        die "No Python 3.12 found. Pass --python /path/to/python3.12 (project requires >=3.12)."
    fi
fi
if [[ "$PYTHON" != /* ]]; then
    PYTHON="$ROOT/$PYTHON"
fi
[[ -x "$PYTHON" ]] || die "Python interpreter is not executable: $PYTHON"
# maturin parses the ABI from the executable name. `.venv/bin/python` is
# rejected; the real CPython binary is named python3.12.
PYTHON="$("$PYTHON" -c 'import os,sys; print(os.path.realpath(sys.executable))')"
[[ -x "$PYTHON" ]] || die "Resolved Python interpreter is not executable: $PYTHON"

PY_MM="$("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
PY_ABI="$("$PYTHON" -c 'import sys; print("cp%d%d" % sys.version_info[:2])')"
PY_FULL="$("$PYTHON" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
[[ "$PY_MM" == "3.12" || "$PY_MM" == "3.13" || "$PY_MM" == "3.14" ]] || die "Python ${PY_FULL} is not supported. Use CPython 3.12+ (the Rust wheel ABI is ${PY_ABI})."

case "$(uname -s)" in
    Linux) PLATFORM=linux ;;
    Darwin) PLATFORM=darwin ;;
    *) die "Host $(uname -s) is not supported. Build the bundle on the target OS; this script does not cross-compile." ;;
esac
ARCH="$(uname -m)"

SEMVER="$(grep -E '^version[[:space:]]*=' "$ROOT/pyproject.toml" | head -1 | sed -E 's/.*"([^"]+)".*/\1/')"
[[ -n "$SEMVER" ]] || die "Cannot parse version from pyproject.toml"

if [[ "$CORE_ONLY" -eq 1 ]]; then
    EXTRAS=()
    EXTRAS_LABEL="core"
elif [[ "$EXTRA_SET" -eq 0 ]]; then
    EXTRAS=(all)
    EXTRAS_LABEL="all"
else
    EXTRAS_LABEL="$(IFS=,; echo "${EXTRAS[*]}")"
fi

INDEX="${UV_DEFAULT_INDEX:-${UV_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}}"
log "Host ${PLATFORM}/${ARCH}  Python ${PY_FULL} (${PY_ABI})  version ${SEMVER}  extras ${EXTRAS_LABEL}"
log "Package index: ${INDEX}"

BUNDLE_NAME="intellect-agent-offline-${PLATFORM}-${ARCH}-${PY_ABI}-${SEMVER}"
STAGING="$ROOT/dist/offline/${BUNDLE_NAME}"
rm -rf "$STAGING"
mkdir -p "$STAGING/wheels" "$STAGING/source"

# ── Rust extension: host release build only ────────────────────────────────
# maturin is invoked with no --target and no universal2 flag. A temporary
# rust-core/.cargo/config.toml is used only when the ambient crates index
# (often a mirror in ~/.cargo/config.toml) cannot be reached. It is removed
# before the source tree is packed.
RUST_OUT="$STAGING/rust-wheel-out"
rm -rf "$RUST_OUT"
mkdir -p "$RUST_OUT"

build_rust() {
    (
        cd "$ROOT/rust-core"
        # --out pins the wheel location even when CARGO_TARGET_DIR is set.
        maturin build --release --interpreter "$PYTHON" --out "$RUST_OUT"
    )
}

write_crates_mirror() {
    local name="$1" url="$2"
    mkdir -p "$ROOT/rust-core/.cargo"
    cat > "$ROOT/rust-core/.cargo/config.toml" <<EOF
# Temporary, created by build-offline-bundle.sh. Not part of the source tree.
[source.crates-io]
replace-with = "${name}"

[source.${name}]
registry = "${url}"
EOF
}

log "Compiling rust-core (maturin --release, no --target)..."
set +e
build_rust
rust_status=$?
set -e
if [[ "$rust_status" -ne 0 ]]; then
    log "Host crates index failed. Retrying through the USTC mirror without changing ~/.cargo/config.toml"
    write_crates_mirror ustc "sparse+https://mirrors.ustc.edu.cn/crates.io-index/"
    set +e
    build_rust
    rust_status=$?
    set -e
    if [[ "$rust_status" -ne 0 ]]; then
        log "USTC mirror failed. Retrying through the Aliyun crates mirror"
        write_crates_mirror aliyun "sparse+https://mirrors.aliyun.com/crates.io-index/"
        build_rust
    fi
fi
remove_crates_mirror

RUST_WHEEL="$(ls -1t "$RUST_OUT"/intellect_community_core-*.whl 2>/dev/null | head -1 || true)"
[[ -n "$RUST_WHEEL" ]] || die "maturin did not produce a wheel in ${RUST_OUT}"
case "$(basename "$RUST_WHEEL")" in
    *universal2*) die "Refusing universal2 wheel $(basename "$RUST_WHEEL"). Rebuild without a fat/cross target." ;;
esac
cp -f "$RUST_WHEEL" "$STAGING/wheels/"
RUST_WHEEL_NAME="$(basename "$RUST_WHEEL")"
rm -rf "$RUST_OUT"
log "Rust wheel → wheels/${RUST_WHEEL_NAME}"

# ── Python source (no project wheel) ────────────────────────────────────────
log "Copying Python source..."
rsync -a \
    --exclude '.git/' \
    --exclude '.venv/' \
    --exclude 'venv/' \
    --exclude 'node_modules/' \
    --exclude 'rust-core/target/' \
    --exclude 'rust-core/.cargo/' \
    --exclude 'dist/' \
    --exclude 'website/' \
    --exclude 'tests/' \
    --exclude '__pycache__/' \
    --exclude '.pytest-cache/' \
    --exclude '.pytest_cache/' \
    --exclude '.mypy_cache/' \
    --exclude '.ruff_cache/' \
    --exclude '.idea/' \
    --exclude '.vscode/' \
    --exclude '*.egg-info/' \
    --exclude '.DS_Store' \
    --exclude '*.pyc' \
    --exclude '.env' \
    --exclude '.envrc' \
    --exclude '*.db' \
    --exclude '*.db-wal' \
    --exclude '*.db-shm' \
    --exclude '*.log' \
    --exclude '.claude/' \
    --exclude '.zcode/' \
    --exclude '.tmp-pr147/' \
    --exclude '/intellect-config/' \
    --exclude '/workspace/' \
    --exclude '/intellect-agent-*.tar' \
    "$ROOT/" "$STAGING/source/"

# Local secrets and runtime data must never ship. .env.example stays.
LEAKED="$(find "$STAGING/source" \( -name '.env' -o -name '.envrc' -o -name '*.db' -o -name '*.log' -o -name 'auth.json' \) -print)"
if [[ -n "$LEAKED" ]]; then
    printf '%s\n' "$LEAKED" >&2
    die "Local secret/runtime files found in the staged source tree (listed above)."
fi

# Drop any native extension that rsync copied from the working tree.
# The one we just compiled is installed below, after the arch check.
find "$STAGING/source/intellect_community_core" -maxdepth 1 \( -name '*.so' -o -name '*.pyd' \) -delete

if [[ -f "$ROOT/ui-tui/dist/entry.js" ]]; then
    mkdir -p "$STAGING/source/intellect_cli/tui_dist"
    cp -f "$ROOT/ui-tui/dist/entry.js" "$STAGING/source/intellect_cli/tui_dist/entry.js"
    log "Bundled existing TUI entry.js (not rebuilt; Node is not compiled)"
else
    log "WARNING: ui-tui/dist/entry.js is missing. Classic CLI still works; intellect --tui will not until a TUI bundle is added."
fi

log "Checking the native extension matches this host..."
"$PYTHON" - "$STAGING/wheels/$RUST_WHEEL_NAME" "$ARCH" "$STAGING/source/intellect_community_core" <<'PY'
import pathlib, subprocess, sys, zipfile

wheel, machine, dest = sys.argv[1:]
dest_path = pathlib.Path(dest)
with zipfile.ZipFile(wheel) as zf:
    names = [n for n in zf.namelist() if n.endswith(".so") or n.endswith(".pyd")]
    if len(names) != 1:
        raise SystemExit(f"expected exactly one native extension in the wheel, found {names!r}")
    payload = zf.read(names[0])
    out = dest_path / pathlib.Path(names[0]).name
    out.write_bytes(payload)
    out.chmod(0o755)

info = subprocess.check_output(["file", "-b", str(out)], text=True)
if "universal binary" in info:
    raise SystemExit("fat/universal binary is not allowed: " + info.strip())
arm = machine in {"arm64", "aarch64"} and ("arm64" in info or "aarch64" in info)
x64 = machine in {"x86_64", "amd64"} and ("x86_64" in info or "x86-64" in info)
if not (arm or x64):
    raise SystemExit(f"extension arch does not match uname -m {machine}: {info.strip()}")
print(info.strip())
PY

if [[ "$PLATFORM" == "darwin" ]] && command -v codesign >/dev/null 2>&1; then
    for so in "$STAGING/source/intellect_community_core"/*.so; do
        codesign -f -s - "$so" >/dev/null 2>&1 || true
    done
fi

log "Import smoke test against the staged source tree..."
PYTHONPATH="$STAGING/source" "$PYTHON" -c 'import intellect_community_core as c; print("rust", c.rust_core_version())'

# ── Vendored wheels ─────────────────────────────────────────────────────────
log "Exporting locked requirements..."
EXPORT_ARGS=(
    export
    --frozen
    --no-dev
    --no-emit-project
    --no-hashes
    --no-header
    --python "$PYTHON"
    -o "$STAGING/requirements.txt"
)
if [[ "${#EXTRAS[@]}" -gt 0 ]]; then
    for extra in "${EXTRAS[@]}"; do
        EXPORT_ARGS+=(--extra "$extra")
    done
fi
uv "${EXPORT_ARGS[@]}"

# Build-time pip lives in a throwaway venv so the project env stays untouched.
# pip download selects wheels for THIS interpreter, so the ABI matches the Rust wheel.
DL_VENV="$(mktemp -d "${TMPDIR:-/tmp}/intellect-offline-dl.XXXXXX")"

log "Downloading wheels for CPython ${PY_MM} (only-binary, no builds)..."
uv venv "$DL_VENV/venv" --python "$PYTHON"
uv pip install --python "$DL_VENV/venv/bin/python" pip
"$DL_VENV/venv/bin/python" -m pip download \
    --only-binary=:all: \
    --index-url "$INDEX" \
    -r "$STAGING/requirements.txt" \
    -d "$STAGING/wheels"
"$DL_VENV/venv/bin/python" -m pip download \
    --only-binary=:all: \
    --index-url "$INDEX" \
    -d "$STAGING/wheels" \
    'pip' 'setuptools>=61,<85' 'wheel'
rm -rf "$DL_VENV"
DL_VENV=""

# ── Bundle metadata + deploy script ─────────────────────────────────────────
cp -f "$ROOT/packaging/offline/deploy.sh" "$STAGING/deploy.sh"
chmod +x "$STAGING/deploy.sh"

cat > "$STAGING/manifest.env" <<EOF
SEMVER=${SEMVER}
PLATFORM=${PLATFORM}
ARCH=${ARCH}
PYTHON_MM=${PY_MM}
PYTHON_FULL=${PY_FULL}
ABI=${PY_ABI}
EXTRAS=${EXTRAS_LABEL}
RUST_WHEEL=${RUST_WHEEL_NAME}
INDEX=${INDEX}
EOF

cat > "$STAGING/README.txt" <<EOF
Intellect Agent ${SEMVER} 离线部署包
平台: ${PLATFORM}/${ARCH}
Python: ${PY_MM}（ABI ${PY_ABI}，构建时用的是 ${PY_FULL}）
依赖集合: ${EXTRAS_LABEL}

这个包在构建机上只编译了 Rust 扩展（maturin --release，没有 --target，
没有交叉编译）。Python 代码是源码。第三方依赖是已经下载好的 wheel，
目标机安装时不访问网络，也不需要 Rust 工具链。

目标机要求:
  - 与本包相同的操作系统和 CPU 架构（${PLATFORM} / ${ARCH}）
  - 已安装 CPython ${PY_MM}（需要带 ensurepip 的完整解释器）
  - 不需要安装 Rust、maturin、Node（经典 CLI）

用法:
  tar -xzf ${BUNDLE_NAME}.tar.gz
  cd ${BUNDLE_NAME}
  ./deploy.sh
  ./deploy.sh --prefix "\$HOME/.intellect/intellect-agent" --bin-dir "\$HOME/.local/bin"
  ./deploy.sh --in-place          # 虚拟环境建在解压目录的 source/ 里
  ./deploy.sh --force             # 覆盖已有安装目录

默认代码目录:
  普通用户  \${INTELLECT_HOME:-\$HOME/.intellect}/intellect-agent
  root      /usr/local/lib/intellect-agent
运行数据、配置、会话仍在 \${INTELLECT_HOME:-\$HOME/.intellect}，不在代码目录里。

intellect --tui 需要目标机自己有 node。本包只附带了已经存在的
ui-tui/dist/entry.js（如果构建机上有），不会在这里编译前端。
EOF

OUT_DIR="$ROOT/dist/offline"
OUT="$OUT_DIR/${BUNDLE_NAME}.tar.gz"
log "Packing ${OUT} ..."
export COPYFILE_DISABLE=1
tar -czf "$OUT" -C "$OUT_DIR" "$BUNDLE_NAME"
if command -v shasum >/dev/null 2>&1; then
    (cd "$OUT_DIR" && shasum -a 256 "${BUNDLE_NAME}.tar.gz" > "${BUNDLE_NAME}.tar.gz.sha256")
elif command -v sha256sum >/dev/null 2>&1; then
    (cd "$OUT_DIR" && sha256sum "${BUNDLE_NAME}.tar.gz" > "${BUNDLE_NAME}.tar.gz.sha256")
fi

log "Done: ${OUT}"
log "Deploy on a matching ${PLATFORM}/${ARCH} host with CPython ${PY_MM}: tar -xzf ... && ./deploy.sh"
