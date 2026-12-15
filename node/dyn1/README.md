# dyn1: retired 2026-12-15

`dwman-test` moved from ge2 to dyn1 on 2026-11-23, then to [dyn2](../dyn2/README.md)
on 2026-12-15 with the same URL. The stopped dyn1 copy no longer exists. Use
dyn2 for current data and see its migration record for the encrypted snapshot.

The [dynamic lifecycle](../../infra/cherry-vpn/LIFECYCLE.md) removed the Amsterdam
VM (`vpn-test`, ID `1066312`), its SSH registration, DNS, monitoring and published
routes. Refresh subscribed clients to use `dyn2-vless`. The workstation proxy
and standalone VPN monitor also use dyn2.

The original encrypted state backend remains at `infra/cherry-vpn/`. Do not
initialize it again or restore pre-destruction state to recreate the VM. A future
VPN node does not need the former DWMan shared HTTPS router.
