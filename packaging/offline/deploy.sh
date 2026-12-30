#!/usr/bin/env bash
# Deploy an offline Intellect Agent bundle produced by
# packaging/scripts/build-offline-bundle.sh.
#
# The bundle contains Python source, a host-native Rust extension wheel,
# and vendored third-party wheels. Nothing is compiled and nothing is
# downloaded here.
#
# Usage (from the extracted bundle directory):
#   ./deploy.sh
#   ./deploy.sh --prefix "$HOME/.intellect/intellect-agent"
#   ./deploy.sh --in-place
#   ./deploy.sh --prefix /opt/intellect-agent --bin-dir /usr/local/bin --force
#
set -euo pipefail

BUNDLE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -d "$BUNDLE/source" || ! -d "$BUNDLE/wheels" || ! -f "$BUNDLE/manifest.env" ]]; then
    echo "请在解压后的离线包目录中运行 deploy.sh（需要 source/、wheels/、manifest.env）。" >&2
    exit 1
fi

# shellcheck disable=SC1091
source "$BUNDLE/manifest.env"

log() { printf '[deploy] %s\n' "$*"; }
die() { printf '[deploy] 错误: %s\n' "$*" >&2; exit 1; }

PREFIX=""
BIN_DIR=""
PYTHON=""
FORCE=0
IN_PLACE=0

usage() {
    sed -n '2,14p' "$0"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --prefix) PREFIX="$2"; shift 2 ;;
        --bin-dir) BIN_DIR="$2"; shift 2 ;;
        --python) PYTHON="$2"; shift 2 ;;
        --force) FORCE=1; shift ;;
        --in-place) IN_PLACE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "未知参数: $1 （./deploy.sh --help）" ;;
    esac
done

if [[ "$(id -u)" -eq 0 ]]; then
    : "${PREFIX:=/usr/local/lib/intellect-agent}"
    : "${BIN_DIR:=/usr/local/bin}"
else
    : "${PREFIX:=${INTELLECT_HOME:-$HOME/.intellect}/intellect-agent}"
    : "${BIN_DIR:=$HOME/.local/bin}"
fi

HOST_OS="$(uname -s)"
HOST_ARCH="$(uname -m)"
case "$HOST_OS" in
    Linux) HOST_PLATFORM=linux ;;
    Darwin) HOST_PLATFORM=darwin ;;
    *) die "只支持 Linux 与 macOS，当前是 ${HOST_OS}" ;;
esac

[[ "$HOST_PLATFORM" == "${PLATFORM}" ]] || die "包平台是 ${PLATFORM}，本机是 ${HOST_PLATFORM}。此包未做交叉编译，不能在其他系统上安装。"
[[ "$HOST_ARCH" == "${ARCH}" ]] || die "包架构是 ${ARCH}，本机是 ${HOST_ARCH}。此包未做交叉编译，不能在其他架构上安装。"

if [[ -z "$PYTHON" ]]; then
    if command -v "python${PYTHON_MM}" >/dev/null 2>&1; then
        PYTHON="$(command -v "python${PYTHON_MM}")"
    elif command -v python3 >/dev/null 2>&1; then
        PYTHON="$(command -v python3)"
    else
        die "未找到 Python ${PYTHON_MM}。请先安装 CPython ${PYTHON_MM}（与本包 ABI ${ABI} 一致）。部署脚本不会下载 Python。"
    fi
fi
[[ -x "$PYTHON" ]] || die "Python 解释器不可执行: $PYTHON"

PY_MM="$("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
[[ "$PY_MM" == "$PYTHON_MM" ]] || die "需要 CPython ${PYTHON_MM}（Rust 扩展 ABI ${ABI}），当前是 ${PY_MM}（$PYTHON）。"

if [[ "$IN_PLACE" -eq 1 ]]; then
    PREFIX="$BUNDLE/source"
    log "就地安装到 ${PREFIX}"
else
    if [[ -e "$PREFIX" && "$FORCE" -eq 0 ]]; then
        die "安装目录已存在: ${PREFIX}。确认覆盖后加 --force。"
    fi
    mkdir -p "$PREFIX"
    log "复制源码到 ${PREFIX}"
    rsync -a --delete --exclude '/venv/' "$BUNDLE/source/" "$PREFIX/"
fi

if [[ -d "$PREFIX/venv" ]]; then
    log "重建虚拟环境 ${PREFIX}/venv"
    rm -rf "$PREFIX/venv"
fi

log "创建虚拟环境（不下载 Python）"
"$PYTHON" -m venv "$PREFIX/venv" || die "python -m venv 失败。请安装带 ensurepip 的 CPython ${PYTHON_MM}。"
VENV_PY="$PREFIX/venv/bin/python"
[[ -x "$VENV_PY" ]] || die "虚拟环境缺少解释器: $VENV_PY"
"$VENV_PY" -m pip --version >/dev/null 2>&1 || die "虚拟环境没有 pip。请换用带 ensurepip 的 CPython ${PYTHON_MM}。"

export PIP_DISABLE_PIP_VERSION_CHECK=1
export PIP_NO_INDEX=1

log "从本地 wheels 安装构建工具与第三方依赖（不访问网络）"
"$VENV_PY" -m pip install --upgrade --no-index --find-links "$BUNDLE/wheels" pip setuptools wheel
"$VENV_PY" -m pip install --no-index --find-links "$BUNDLE/wheels" -r "$BUNDLE/requirements.txt"

RUST_WHEEL_PATH="$BUNDLE/wheels/$RUST_WHEEL"
[[ -f "$RUST_WHEEL_PATH" ]] || die "缺少 Rust wheel: $RUST_WHEEL_PATH"
log "安装已编译的 Rust 扩展 ${RUST_WHEEL}"
"$VENV_PY" -m pip install --no-index --no-deps --find-links "$BUNDLE/wheels" "$RUST_WHEEL_PATH"

log "以源码方式安装 intellect-agent（editable 只用于生成命令入口，不打包成 wheel）"
"$VENV_PY" -m pip install --no-index --no-deps --no-build-isolation -e "$PREFIX"

# pyproject 的 setuptools 配置没有覆盖全部顶层模块（例如 intellect_rust.py、state/）。
# 源码部署直接把代码目录放进 sys.path，行为与在源码树里运行一致。
SITE="$("$VENV_PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
printf '%s\n' "$PREFIX" > "$SITE/intellect_agent_source.pth"

# Keep a copy of the extension beside the source package so imports still
# resolve when the install prefix itself is on sys.path.
SO_SRC="$("$VENV_PY" -c 'import intellect_community_core, os; print(os.path.dirname(intellect_community_core.__file__))')"
shopt -s nullglob
copied=0
for ext in "$SO_SRC"/*.so "$SO_SRC"/*.pyd; do
    cp -f "$ext" "$PREFIX/intellect_community_core/"
    copied=1
done
shopt -u nullglob
[[ "$copied" -eq 1 ]] || die "虚拟环境里没有找到 intellect_community_core 扩展文件。"

if [[ "$HOST_PLATFORM" == "darwin" ]] && command -v codesign >/dev/null 2>&1; then
    for ext in "$PREFIX/intellect_community_core"/*.so "$SO_SRC"/*.so; do
        [[ -f "$ext" ]] || continue
        codesign -f -s - "$ext" >/dev/null 2>&1 || true
    done
fi

log "校验导入"
"$VENV_PY" -c 'import intellect_community_core as c; print("intellect_community_core", c.rust_core_version())'
"$VENV_PY" -c 'import intellect_cli, run_agent; print("intellect-agent source OK", intellect_cli.__file__)'

mkdir -p "$BIN_DIR"
ln -sfn "$PREFIX/venv/bin/intellect" "$BIN_DIR/intellect"
ln -sfn "$PREFIX/venv/bin/intellect-agent" "$BIN_DIR/intellect-agent"
if [[ -x "$PREFIX/venv/bin/intellect-acp" ]]; then
    ln -sfn "$PREFIX/venv/bin/intellect-acp" "$BIN_DIR/intellect-acp"
fi

log "完成。"
log "代码目录: ${PREFIX}"
log "命令: ${BIN_DIR}/intellect"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) log "把 ${BIN_DIR} 加入 PATH 后再运行 intellect，例如: export PATH=\"${BIN_DIR}:\$PATH\"" ;;
esac
log "数据目录仍是 \${INTELLECT_HOME:-~/.intellect}，与代码目录分开。"
log "经典 CLI 不需要 Node。使用 intellect --tui 时，目标机需要自行提供 node（本包不包含 Node，也不编译前端）。"
