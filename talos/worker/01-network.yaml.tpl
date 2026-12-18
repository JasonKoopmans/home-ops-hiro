# The worker's NIC and address: the same LinkAliasConfig and LinkConfig as
# control-plane/01-network.yaml.tpl, without the Layer2VIPConfig (the VIP is only
# valid on control-plane nodes, and is elected through etcd, which a worker has
# no part in). Per-node values come from `data` in topf.yaml. A .tpl file is
# parsed in full, comments included, so no double-brace pairs in comments.
---
apiVersion: v1alpha1
kind: LinkAliasConfig
name: ethSel0
selector:
  match: glob("{{ .Node.Data.mac }}", mac(link.hardware_addr))
---
apiVersion: v1alpha1
kind: LinkConfig
name: ethSel0
mtu: 1500
addresses:
  - address: {{ .Node.IP }}/24
routes:
  - gateway: 192.168.25.1
