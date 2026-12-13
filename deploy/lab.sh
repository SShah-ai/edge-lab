#!/usr/bin/env bash
# Single-machine lab (milestone 5). The normal system is the edge site; a
# network namespace is the cloud site; a virtual cable (a veth pair) joins
# them. netem on both ends of the cable emulates the WAN between the sites.
#
# Nothing else on the machine changes: no other interface, route, firewall
# rule or forwarding setting is touched, and the namespace has no route to
# the LAN or the internet. `down` removes everything `up` created.
#
# Usage, as root through sudo, from the repository folder:
#   sudo deploy/lab.sh up                  create the namespace and the cable
#   sudo deploy/lab.sh wan DELAY JITTER    delay each direction by DELAY ms, +/- JITTER ms
#   sudo deploy/lab.sh cut                 drop every packet on the cable (an outage)
#   sudo deploy/lab.sh clear               remove delay and loss
#   sudo deploy/lab.sh status              show the cable's addresses and netem settings
#   sudo deploy/lab.sh cloud CMD [ARG...]  run CMD at the cloud site, as the calling user
#   sudo deploy/lab.sh down                remove the namespace and the cable
#
# Addresses: 198.18.0.0/15 is set aside for network benchmark testing
# (RFC 2544, listed in RFC 6890); home and office networks do not use it. The
# cable uses two addresses from it. `up` refuses to start if any address in
# that range is already configured on this machine.

set -euo pipefail

NS=edgelab-cloud
EDGE_IF=el-edge   # interface names are limited to 15 characters
CLOUD_IF=el-cloud
EDGE_ADDR=198.18.0.1
CLOUD_ADDR=198.18.0.2
PREFIX=30         # a /30 holds exactly these two addresses

die() {
    echo "lab.sh: $*" >&2
    exit 1
}

ns_exists() {
    ip netns list | grep -qw "$NS"
}

# Apply the same netem settings to both ends, so each direction is affected.
netem_both() {
    tc qdisc replace dev "$EDGE_IF" root netem "$@"
    ip netns exec "$NS" tc qdisc replace dev "$CLOUD_IF" root netem "$@"
}

[[ $EUID -eq 0 ]] || die "run with sudo"

case "${1:-}" in
up)
    ns_exists && die "namespace $NS already exists; run down first"
    if ip -o addr show | grep -q ' inet 198\.1[89]\.'; then
        die "an address in 198.18.0.0/15 is already in use on this machine; not touching it"
    fi
    ip netns add "$NS"
    ip link add "$EDGE_IF" type veth peer name "$CLOUD_IF" netns "$NS"
    ip addr add "$EDGE_ADDR/$PREFIX" dev "$EDGE_IF"
    ip link set "$EDGE_IF" up
    ip -n "$NS" addr add "$CLOUD_ADDR/$PREFIX" dev "$CLOUD_IF"
    ip -n "$NS" link set "$CLOUD_IF" up
    ip -n "$NS" link set lo up
    echo "lab up: edge $EDGE_ADDR on $EDGE_IF <-> cloud $CLOUD_ADDR on $CLOUD_IF (namespace $NS)"
    ;;
wan)
    [[ $# -eq 3 && $2 =~ ^[0-9]+$ && $3 =~ ^[0-9]+$ ]] || die "usage: wan DELAY_MS JITTER_MS (whole numbers)"
    ns_exists || die "the lab is not up"
    netem_both delay "${2}ms" "${3}ms"
    echo "WAN: ${2} ms +/- ${3} ms each way"
    ;;
cut)
    ns_exists || die "the lab is not up"
    netem_both loss 100%
    echo "WAN cut: every packet on the cable is dropped"
    ;;
clear)
    ns_exists || die "the lab is not up"
    tc qdisc del dev "$EDGE_IF" root 2>/dev/null || true
    ip netns exec "$NS" tc qdisc del dev "$CLOUD_IF" root 2>/dev/null || true
    echo "WAN cleared: no delay, no loss"
    ;;
status)
    ns_exists || die "the lab is not up"
    ip -brief addr show dev "$EDGE_IF"
    ip -n "$NS" -brief addr show dev "$CLOUD_IF"
    tc qdisc show dev "$EDGE_IF"
    ip netns exec "$NS" tc qdisc show dev "$CLOUD_IF"
    ;;
cloud)
    shift
    [[ $# -ge 1 ]] || die "usage: cloud CMD [ARG...]"
    [[ -n ${SUDO_USER:-} ]] || die "run through sudo, so the command can run as your own user"
    ns_exists || die "the lab is not up"
    # Enter the namespace as root, then drop back to the calling user.
    exec ip netns exec "$NS" sudo -u "$SUDO_USER" -- "$@"
    ;;
down)
    ns_exists || die "the lab is not up"
    ip netns del "$NS"  # deleting the namespace also deletes both ends of the cable
    for _ in $(seq 50); do  # the kernel removes the edge end a moment later
        ip link show "$EDGE_IF" >/dev/null 2>&1 || break
        sleep 0.1
    done
    echo "lab down"
    ;;
*)
    sed -n '/^# Usage/,/^#   sudo deploy\/lab.sh down/p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
