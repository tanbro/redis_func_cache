#!/bin/bash

set -e

export SETUPTOOLS_SCM_PRETEND_VERSION=0

# uv 不读取任何 PIP_* 环境变量：把 pip 配置的镜像源映射给 uv
if [ -z "${UV_DEFAULT_INDEX:-}" ] && [ -n "${PIP_INDEX_URL:-}" ]; then
    export UV_DEFAULT_INDEX="${PIP_INDEX_URL}"
fi

# manylinux 基础镜像已自带全部所需 Python，禁止 uv 额外下载
export UV_PYTHON_DOWNLOADS=never

# coverage 数据放 /tmp：工作区 bind mount 里可能有宿主机（Windows）跑测试留下的
# .coverage，其绝对路径在容器里无法解析，会产生大量 couldn't-parse 警告
export COVERAGE_FILE=/tmp/.coverage

log() {
    echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

# uv.lock 不进 SCM（gitignore *.lock）：首次运行生成一次，
# 之后 uv run --frozen 全程只读使用，绝不改写
if [ ! -f uv.lock ]; then
    log "Generating uv.lock..."
    uv lock
fi

# lint 与静态类型检查已收口到 pre-commit（见 .pre-commit-config.yaml），
# 由 CI 的 lint job 全量执行；本脚本只负责多版本 pytest。

read -r -a PYTHON_LIST <<< "${PYTHON_LIST:-3.11 3.12 3.13 3.14 3.15}"
read -r -a BACKEND_LIST <<< "${BACKEND_LIST:-redis valkey glide}"
for PYTHON in "${PYTHON_LIST[@]}"; do
    # 各版本固定独立路径，配合容器里的 volume 跨次运行增量复用
    export UV_PROJECT_ENVIRONMENT="/venvs/${PYTHON}"

    # 每个客户端家族全量跑一遍套件（FUNC_CACHE_TEST_BACKEND，见 tests/_catches.py）：
    # 这是"不假定 redis-py/valkey-py 同构"的实证机制，而非抽样。
    # glide 轮子只发布到 Python <= 3.14；3.15 腿跳过 glide。
    BACKENDS=("${BACKEND_LIST[@]}")
    if [ "${PYTHON}" = "3.15" ]; then
        BACKENDS=("${BACKENDS[@]/glide/}")
        BACKENDS=("${BACKENDS[@]}")
    fi
    for BACKEND in "${BACKENDS[@]}"; do
        log "================================================================"
        log "Begin of Python ${PYTHON} pytest (backend: ${BACKEND})"
        log "================================================================"

        case "${BACKEND}" in
            redis)
                export FUNC_CACHE_TEST_BACKEND=redis
                export REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6379}"
                unset VALKEY_URL VALKEY_CLUSTER_NODES
                ;;
            valkey)
                export FUNC_CACHE_TEST_BACKEND=valkey
                export VALKEY_URL="${VALKEY_URL:-redis://127.0.0.1:6390}"
                export VALKEY_CLUSTER_NODES="${VALKEY_CLUSTER_NODES:-127.0.0.1:6391 127.0.0.1:6392 127.0.0.1:6393}"
                unset REDIS_URL REDIS_CLUSTER_NODES GLIDE_URL GLIDE_CLUSTER_NODES
                ;;
            glide)
                export FUNC_CACHE_TEST_BACKEND=glide
                export GLIDE_URL="${GLIDE_URL:-redis://127.0.0.1:6390}"
                export GLIDE_CLUSTER_NODES="${GLIDE_CLUSTER_NODES:-127.0.0.1:6391 127.0.0.1:6392 127.0.0.1:6393}"
                unset REDIS_URL REDIS_CLUSTER_NODES VALKEY_URL VALKEY_CLUSTER_NODES
                ;;
            *)
                log "Unknown backend: ${BACKEND}" >&2
                exit 2
                ;;
        esac

        # uv run 自动完成 sync，失败时 set -e 会带着 uv 的真实退出码退出
        uv run --python "${PYTHON}" --frozen --all-extras --no-dev --group test pytest --cov

        log "*****************************************************************"
        log "End of Python ${PYTHON} pytest (backend: ${BACKEND}): SUCCESS"
        log "*****************************************************************"
        echo
    done
done
