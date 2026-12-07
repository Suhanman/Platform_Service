#!/usr/bin/env bash
# 미니 PC 방화벽 — 443(Caddy) 은 클러스터 공인 IP 만 받는다
# 설계: prjoect_Develop/first_step_plan.md 3-6-7 / 결정: first_step_poc.md P1 (가. 스크립트 + systemd)
#
#   sudo ./firewall.sh apply     규칙 적용 (기본값). 이미 같은 규칙이 있으면 아무것도 안 함
#   sudo ./firewall.sh remove    이 스크립트가 넣은 규칙만 제거
#   sudo ./firewall.sh status    DOCKER-USER 체인 출력
#
# 왜 ufw 가 아니라 DOCKER-USER 인가: Docker 는 `ports:` 로 연 포트를 iptables 에 직접 등록해
# ufw 규칙을 거치지 않고 컨테이너로 보낸다. 컨테이너로 가는 트래픽은 DOCKER-USER 체인에서만 막을 수 있다.
#
# 값:
#   CLUSTER_PUBLIC_IP  같은 폴더 .env 에서 이 한 줄만 읽는다 (.env 는 토큰이 있어 source 하지 않음)
#   FW_IFACE           외부 인터페이스. 비우면 기본 경로(ip route get 1.1.1.1)의 dev 로 자동 결정
#   ENV_FILE           .env 경로를 바꿀 때만
#
# 범위: IPv4 만. llm.studylink.click 은 A 레코드(ipTIME DDNS)만 있어 IPv6 로 들어올 경로가 없다.
# 80 은 막지 않는다 — Let's Encrypt 인증서 발급·갱신(HTTP-01)용, Caddy 는 80 에서 https 리다이렉트만 한다.
set -euo pipefail

TAG="llm-firewall"                      # 규칙 식별용 주석 — remove·중복 검사의 기준
CHAIN="DOCKER-USER"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-$DIR/.env}"

log() { echo "[$TAG] $*"; }
die() { echo "[$TAG] 오류: $*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "root 권한 필요 (sudo 로 실행)"
command -v iptables >/dev/null || die "iptables 명령 없음"

read_cluster_ip() {
  [[ -r "$ENV_FILE" ]] || die "$ENV_FILE 을 읽을 수 없음"
  local ip
  ip="$(sed -n 's/^[[:space:]]*CLUSTER_PUBLIC_IP[[:space:]]*=[[:space:]]*//p' "$ENV_FILE" | tail -n 1 | tr -d "\"' \r")"
  [[ -n "$ip" ]] || die "$ENV_FILE 에 CLUSTER_PUBLIC_IP 값이 없음"
  [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "CLUSTER_PUBLIC_IP 형식 오류: $ip"
  local o
  for o in ${ip//./ }; do (( o <= 255 )) || die "CLUSTER_PUBLIC_IP 형식 오류: $ip"; done
  echo "$ip"
}

detect_iface() {
  if [[ -n "${FW_IFACE:-}" ]]; then echo "$FW_IFACE"; return; fi
  local dev
  dev="$(ip route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit }}')"
  [[ -n "$dev" ]] || die "외부 인터페이스를 찾지 못함 — FW_IFACE 로 지정"
  echo "$dev"
}

wait_chain() {
  # systemd 가 docker 시작 직후 실행할 때 체인이 아직 없을 수 있다 → 최대 30초 대기
  local i
  for i in $(seq 1 30); do
    iptables -n -L "$CHAIN" >/dev/null 2>&1 && return 0
    sleep 1
  done
  die "$CHAIN 체인이 없음 — Docker 가 실행 중인지, Docker 방화벽 백엔드가 iptables 인지 확인"
}

remove_rules() {
  # TAG 주석이 붙은 규칙만 지운다 (Docker 나 사람이 넣은 다른 규칙은 건드리지 않음)
  local line n=0
  while read -r line; do
    local -a args
    read -ra args <<< "${line/#-A /-D }"
    iptables "${args[@]}"
    n=$((n + 1))
  done < <(iptables -S "$CHAIN" | grep -- "--comment $TAG" || true)
  log "기존 규칙 ${n}개 제거"
}

apply() {
  local ip iface
  ip="$(read_cluster_ip)"
  iface="$(detect_iface)"
  wait_chain
  # 원래 목적지 포트(DNAT 전) 443 기준 — Docker 문서 권장 방식. 들어오는 새 연결만 해당,
  # 미니 PC 가 밖으로 나가는 연결(인증서 갱신·모델 다운로드)의 응답은 영향 없음
  local -a rule=(-i "$iface" -p tcp -m conntrack --ctorigdstport 443 --ctdir ORIGINAL
                 ! -s "$ip" -m comment --comment "$TAG" -j DROP)
  if iptables -C "$CHAIN" "${rule[@]}" 2>/dev/null; then
    log "이미 적용됨 (iface=$iface, 허용 IP=$ip) — 변경 없음"
    return
  fi
  remove_rules                           # IP·인터페이스가 바뀐 예전 규칙 정리
  iptables -I "$CHAIN" 1 "${rule[@]}"
  log "적용: $iface 로 들어오는 443 은 $ip 만 허용"
}

case "${1:-apply}" in
  apply)  apply ;;
  remove) wait_chain; remove_rules ;;
  status) iptables -L "$CHAIN" -n -v --line-numbers ;;
  *)      die "사용법: $0 [apply|remove|status]" ;;
esac
