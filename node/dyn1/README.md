# dyn1: Amsterdam VPN

Recreated on 2026-12-21 as a dedicated VPN exit on the B2 1 TB plan.
`akorz-dyn1.duckdns.org` uses the floating IPv4; management and outbound
traffic use the primary address. Dyn1 is the published default after dyn2's retirement.

**Workstation recovery (2026-12-24):** Direct workstation connections to the
floating IP stalled after the relay was recreated. The [workstation relay](../../playbooks/sing-box-configs/README.md#workstation-hops)
now carries VLESS through `vpnprobe` on the primary address, pinned to the host's
SSH key instead of the container's. HTTPS, Telegram and VLESS UDP checks passed.
Standalone VPN probes still test the direct routes, not this relay.

## Earlier ingress tests

After the 2026-12-21 rotation, workstation DNS matched the
floating IP, ping worked and TCP connections opened on 2222, 443 and 8443.
HTTPS through SSH, Naïve and VLESS still failed from the workstation, so the
playbook stopped before registration.

Paired workstation/dyn1 packet captures (17:54–17:56 UTC) showed TCP handshakes
on the floating IP but neither side received the other's SSH greeting (22 and
2222). The same host SSH daemon reached host-key exchange on the primary IP.
The workstation retransmitted HTTP (80), TLS (443) and VLESS (8443) data that
never appeared on dyn1's public interface. With only a temporary dyn2 relay
added, the same workstation core and dyn1 credentials passed all three HTTPS
and exit IP checks plus both VLESS STUN checks. This isolates a direct-path
problem, not a specific network operator. Relay success does not qualify for
publication.

To [retest and publish](../../infra/cherry-vpn/LIFECYCLE.md#find-an-ingress-reachable-directly-from-the-workstation)
the full set of choices if at least one direct protocol works, without ordering another IP:

```sh
ansible-playbook -i hosts -i infra/cherry-vpn/nodes/dyn1/private/inventory.yaml \
  --vault-password-file .ansible_pass infra/cherry-vpn/publish.yaml -e dyn_node=dyn1 -e dyn_publish_any=true
```

Use the existing `infra/cherry-vpn/` backend. On controller handoff, restore
its current encrypted state and Vault, and link the private `node.auto.tfvars.json`
from the shared `cherry-vpn/` directory alongside `terraform.tfvars`. The override
keeps dyn1's plan and billable floating IP out of the defaults for new nodes.

## Previous VM (retired 2026-12-15)

`dwman-test` moved from ge2 to dyn1 on 2026-11-23, then to [dyn2](../dyn2/README.md)
on 2026-12-15 with the same URL. The stopped dyn1 copy no longer exists. Use
dyn2 for current data and see its migration record for the encrypted snapshot.

The [dynamic lifecycle](../../infra/cherry-vpn/LIFECYCLE.md) removed the Amsterdam
VM (`vpn-test`, ID `1066312`), its SSH registration, DNS, monitoring and published
routes. Refresh subscribed clients to use `dyn2-vless`. The workstation proxy
and standalone VPN monitor also use dyn2.

Do not restore the old VM's state or its DWMan shared HTTPS router.
