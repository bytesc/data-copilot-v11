#!/usr/bin/env bash
# ============================================================
# 一键编排：data-copilot-v11 的 6 个独立单容器部署（Linux/macOS 用）。
#
# 本脚本只是把 docker/docker-cmd.txt 里那组「各自独立 project」的 docker compose
# 命令按顺序串起来执行，不新增/修改任何 compose 文件，不合并 project，不引入共享
# 网络 —— 因此完全保留「6 个独立单容器、走宿主机发布端口互访」的现有模型。
#
# 顺序：querydb -> sysdb -> authdb -> auth -> backend -> frontend
#
# 用法：
#   ./start-all.sh                 # 一键启动（不重建镜像）
#   ./start-all.sh up build        # 一键启动并重建 auth/backend/frontend 镜像
#   ./start-all.sh status          # 只看 6 个容器状态
#   ./start-all.sh logs            # 看每个 stack 最近日志
#   ./start-all.sh down            # 一键停止（反序）
#   ./start-all.sh restart [build] # 一键重启（反序停、顺序起）
# ============================================================
set -euo pipefail

ACTION="${1:-up}"
BUILD="${2:-}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOCKER_DIR="$ROOT/docker"

# 顺序即启动顺序；停止时反序。
PROJECTS=(dc-querydb dc-sysdb dc-authdb dc-auth dc-backend dc-frontend)
FILES=(docker-compose.querydb.yml docker-compose.sysdb.yml docker-compose.authdb.yml \
       docker-compose.auth.yml docker-compose.backend.yml docker-compose.frontend.yml)
# 是否需要 build（库不需要）。
IS_BUILD=(0 0 0 1 1 1)

command -v docker >/dev/null 2>&1 || { echo "未找到 docker 命令，请先安装并启动 Docker。" >&2; exit 1; }

assert_prereqs() {
  local missing=() t
  for t in "$ROOT/auth_service_token.txt" "$ROOT/authserver/auth_service_token.txt"; do
    [[ -f "$t" ]] || missing+=("$t")
  done
  if (( ${#missing[@]} > 0 )); then
    echo "缺少共享凭证文件（两文件内容需一致，且已在 .gitignore 中）：" >&2
    printf '  - %s\n' "${missing[@]}" >&2
    exit 1
  fi
}

run_compose() {  # $1=project $2=file 其余=compose 参数
  local project="$1" file="$2"; shift 2
  local path="$DOCKER_DIR/$file"
  [[ -f "$path" ]] || { echo "找不到 compose 文件: $path" >&2; exit 1; }
  echo "==> [$project] docker compose $*"
  docker compose -f "$path" -p "$project" "$@"
}

start_one() {  # $1=index
  local i="$1" args=(up -d)
  if [[ "$BUILD" == "build" && "${IS_BUILD[$i]}" == "1" ]]; then args+=(--build); fi
  run_compose "${PROJECTS[$i]}" "${FILES[$i]}" "${args[@]}"
}

case "$ACTION" in
  up)
    assert_prereqs
    for i in "${!PROJECTS[@]}"; do start_one "$i"; done
    echo
    echo "完成。前端 http://localhost:8038/ ，后端 http://localhost:8008/ ，authserver :9000 。"
    ;;
  restart)
    assert_prereqs
    for (( i=${#PROJECTS[@]}-1; i>=0; i-- )); do run_compose "${PROJECTS[$i]}" "${FILES[$i]}" down; done
    for i in "${!PROJECTS[@]}"; do start_one "$i"; done
    echo; echo "重启完成。"
    ;;
  down)
    for (( i=${#PROJECTS[@]}-1; i>=0; i-- )); do run_compose "${PROJECTS[$i]}" "${FILES[$i]}" down; done
    echo; echo "已停止全部 6 个容器（数据卷保留，未加 -v）。"
    ;;
  logs)
    for i in "${!PROJECTS[@]}"; do run_compose "${PROJECTS[$i]}" "${FILES[$i]}" logs --tail 50; done
    ;;
  status)
    docker ps -a --filter "name=data-copilot-" --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"
    ;;
  *)
    echo "未知动作: $ACTION（可用: up | down | restart | logs | status）" >&2
    exit 2
    ;;
esac
