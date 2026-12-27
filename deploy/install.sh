#!/usr/bin/env bash
# 安装/更新 jd-bean-checkin 到 systemd（需要 root）
# 用法：sudo ./deploy/install.sh
set -euo pipefail

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "请使用 root 运行：sudo $0" >&2
  exit 1
fi

APP_DIR="${APP_DIR:-/opt/jd-bean-checkin}"
ENV_FILE="${ENV_FILE:-/etc/jd-bean-checkin.env}"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

install -d -m 755 "$APP_DIR"
chmod 755 "$APP_DIR"
if [[ "$SRC_DIR/jd_bean.py" != "$APP_DIR/jd_bean.py" ]]; then
  install -m 755 "$SRC_DIR/jd_bean.py" "$APP_DIR/jd_bean.py"
else
  chmod 755 "$APP_DIR/jd_bean.py"
fi

if [[ "$SRC_DIR/deploy/jd-bean-checkin.env.example" != "$ENV_FILE" && ! -f "$ENV_FILE" ]]; then
  install -m 600 "$SRC_DIR/deploy/jd-bean-checkin.env.example" "$ENV_FILE"
  echo "已生成 $ENV_FILE（权限 600），请先填入真实的 JD_COOKIE。"
else
  [[ -f "$ENV_FILE" ]] && chmod 600 "$ENV_FILE"
  echo "保留现有 $ENV_FILE（权限已设为 600）。"
fi

install -m 644 "$SRC_DIR/deploy/jd-bean-checkin.service" /etc/systemd/system/jd-bean-checkin.service
install -m 644 "$SRC_DIR/deploy/jd-bean-checkin.timer" /etc/systemd/system/jd-bean-checkin.timer

systemctl daemon-reload
systemctl enable --now jd-bean-checkin.timer

echo "安装完成："
echo "  代码目录：$APP_DIR"
echo "  环境文件：$ENV_FILE"
echo "  定时器：systemctl list-timers --all | grep jd-bean"
echo "  手动运行：systemctl start jd-bean-checkin.service"
echo "  查看日志：journalctl -u jd-bean-checkin.service -n 50 --no-pager"
