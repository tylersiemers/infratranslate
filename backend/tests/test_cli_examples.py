"""CLI examples -> Jinja2 inference. All configs here are synthetic."""

import pytest

from infratranslate.cli_examples import InferError, Overrides, infer
from infratranslate.cli_examples.infer import classify
from infratranslate.cli_examples.parse import flatten, parse

IOS_A = """\
interface GigabitEthernet0/0/1.100
 description Customer A circuit 1001
 encapsulation dot1q 100
 vrf forwarding CUST_A
 ip address 10.1.1.1 255.255.255.252
!
"""
IOS_B = """\
interface GigabitEthernet0/0/2.200
 description Bank B circuit 2002
 encapsulation dot1q 200
 vrf forwarding CUST_B
 ip address 10.2.2.1 255.255.255.252
 shutdown
!
"""

XR_A = """\
interface Bundle-Ether10.501
 description CUST-ACME | 1G | ckt 501
 vrf ACME
 ipv4 address 192.0.2.1 255.255.255.252
 encapsulation dot1q 501
!
router bgp 65000
 vrf ACME
  rd 65000:501
  address-family ipv4 unicast
  !
  neighbor 192.0.2.2
   remote-as 64512
   description ACME-CE
   address-family ipv4 unicast
    route-policy PASS in
    route-policy ACME-OUT out
   !
  !
 !
!
"""
XR_B = """\
interface Bundle-Ether20.602
 description CUST-GLOBEX | 10G | ckt 602
 vrf GLOBEX
 ipv4 address 198.51.100.5 255.255.255.252
 encapsulation dot1q 602
 shutdown
!
router bgp 65000
 vrf GLOBEX
  rd 65000:602
  address-family ipv4 unicast
  !
  neighbor 198.51.100.6
   remote-as 64513
   description GLOBEX-CE
   address-family ipv4 unicast
    route-policy PASS in
    route-policy GLOBEX-OUT out
   !
  !
  neighbor 198.51.100.7
   remote-as 64513
   description GLOBEX-CE2
  !
 !
!
"""
XR_C = """\
interface Bundle-Ether10.733
 description CUST-INITECH | 1G | ckt 733
 vrf INITECH
 ipv4 address 203.0.113.9 255.255.255.252
 encapsulation dot1q 733
!
router bgp 65000
 vrf INITECH
  rd 65000:733
  address-family ipv4 unicast
  !
  neighbor 203.0.113.10
   remote-as 64514
   description INITECH-CE
   address-family ipv4 unicast
    route-policy PASS in
    route-policy INITECH-OUT out
"""


def var(r, name):
    return next(v for v in r.variables if v.name == name)


def test_design_example():
    r = infer([IOS_A, IOS_B], "sub-interface")
    assert r.template == (
        "interface GigabitEthernet{{ interface_id }}.{{ vlan }}\n"
        " description {{ description }}\n"
        " encapsulation dot1q {{ vlan }}\n"
        " vrf forwarding {{ vrf }}\n"
        " ip address {{ ip_address }} 255.255.255.252\n"
        "{% if shutdown %}\n"
        " shutdown\n"
        "{% endif %}\n")
    assert r.inputs[0] == {"interface_id": "0/0/1", "vlan": 100,
                           "description": "Customer A circuit 1001", "vrf": "CUST_A",
                           "ip_address": "10.1.1.1", "shutdown": False}
    assert r.inputs[1]["shutdown"] is True and r.inputs[1]["vlan"] == 200
    assert all(x["ok"] for x in r.roundtrip) and r.confidence == 1.0
    assert len(var(r, "vlan").slots) == 2  # linked: sub-interface number and dot1q
    assert r.findings == []


def test_xr_three_examples_nested_and_optional():
    r = infer([XR_A, XR_B, XR_C], "xr-l3vpn")
    assert all(x["ok"] for x in r.roundtrip), [x["diff"] for x in r.roundtrip]
    t = r.template
    assert "interface Bundle-Ether{{ bundle_id }}.{{ vlan }}" in t
    assert " vrf {{ vrf }}\n" in t and len(var(r, "vrf").slots) == 2
    assert "  rd {{ rd }}" in t and "router bgp 65000\n" in t  # constant AS stays literal
    assert "  neighbor {{ neighbor_ip }}\n" in t
    assert "route-policy PASS in" in t  # same in every example: literal
    # The first neighbour pairs with the first neighbour; GLOBEX's extra one is optional.
    assert var(r, "neighbor_ip").values == ["192.0.2.2", "198.51.100.6", "203.0.113.10"]
    assert var(r, "remote_as").type == "integer"
    assert {v.name for v in r.variables} >= {"interface_description", "neighbor_description"}
    assert [f["rule"] for f in r.findings] == ["CLI001"]  # loops come later
    assert not any(f["rule"] == "CLI004" for f in r.findings)


def test_single_example_click_to_variable():
    r = infer([IOS_A])
    assert all(x["ok"] for x in r.roundtrip)
    assert "{{" not in r.template and [f["rule"] for f in r.findings] == ["CLI003"]
    ids = {row_piece["text"]: row_piece["id"] for row in r.rows if row["kind"] == "line"
           for w in row["words"] for row_piece in w["pieces"] if row_piece["kind"] == "lit"}
    r2 = infer([IOS_A], overrides=Overrides(make_variable=[ids["10.1.1.1"], ids["CUST_A"]]))
    assert " ip address {{ ip_address }} 255.255.255.252" in r2.template
    assert " vrf forwarding {{ vrf }}" in r2.template
    assert r2.inputs == [{"vrf": "CUST_A", "ip_address": "10.1.1.1"}]
    assert all(x["ok"] for x in r2.roundtrip)


def test_constant_value_can_become_a_variable():
    r = infer([IOS_A, IOS_B])
    mask_id = next(p["id"] for row in r.rows if row["kind"] == "line" for w in row["words"]
                   for p in w["pieces"] if p.get("text") == "255.255.255.252")
    r2 = infer([IOS_A, IOS_B], overrides=Overrides(make_variable=[mask_id]))
    assert "{{ ip_address }} {{ netmask }}" in r2.template
    assert var(r2, "netmask").type == "netmask" and all(x["ok"] for x in r2.roundtrip)


def test_rename_and_unlink():
    r = infer([IOS_A, IOS_B], overrides=Overrides(rename={"vlan": "s_vlan"}))
    assert "encapsulation dot1q {{ s_vlan }}" in r.template
    dot1q_slot = next(s.id for s in var(r, "s_vlan").slots if s.ctx.get("prev") == "dot1q")
    r2 = infer([IOS_A, IOS_B], overrides=Overrides(unlink=[dot1q_slot]))
    assert "interface GigabitEthernet{{ interface_id }}.{{ subinterface }}" in r2.template
    assert "encapsulation dot1q {{ vlan }}" in r2.template
    assert all(x["ok"] for x in r2.roundtrip)


@pytest.mark.parametrize("new", ["1bad", "has space", "if", "description"])
def test_bad_renames_are_refused(new):
    with pytest.raises(InferError):
        infer([IOS_A, IOS_B], overrides=Overrides(rename={"vlan": new}))


def test_optional_line_with_its_own_value_uses_is_defined():
    a = "interface Gi1\n ip address 10.0.0.1 255.255.255.0\n"
    b = "interface Gi2\n ip address 10.0.1.1 255.255.255.0\n ip helper-address 10.9.9.9\n"
    c = "interface Gi3\n ip address 10.0.2.1 255.255.255.0\n ip helper-address 10.9.9.10\n"
    r = infer([a, b, c])
    assert "{% if helper_address is defined %}\n ip helper-address {{ helper_address }}\n" \
        in r.template
    assert "helper_address" not in r.inputs[0]
    assert all(x["ok"] for x in r.roundtrip)


def test_optional_word_inside_a_line():
    a = "interface Gi1\n switchport trunk allowed vlan 10,20\n"
    b = "interface Gi2\n switchport trunk allowed vlan add 30\n"
    r = infer([a, b])
    assert all(x["ok"] for x in r.roundtrip), [x["diff"] for x in r.roundtrip]


def test_leading_zero_numbers_stay_strings():
    r = infer(["vlan 010\n name A\n", "vlan 020\n name B\n"])
    assert var(r, "vlan").type == "string" and r.inputs[0]["vlan"] == "010"
    assert all(x["ok"] for x in r.roundtrip)


def test_jinja_syntax_in_config_is_escaped():
    a = "banner motd {{ hi }}\nhostname r1\n"
    b = "banner motd {{ hi }}\nhostname r2\n"
    r = infer([a, b])
    assert all(x["ok"] for x in r.roundtrip)
    assert r.inputs == [{"hostname": "r1"}, {"hostname": "r2"}]


@pytest.mark.parametrize("value, kind", [
    ("100", "integer"), ("0100", "string"), ("10.0.0.1", "ipv4"),
    ("255.255.255.252", "netmask"), ("0.0.0.255", "ipv4"), ("2001:db8::1", "ipv6"),
    ("10.0.0.0/24", "ipv4_prefix"), ("65000:100", "route_distinguisher"),
    ("aabb.ccdd.eeff", "mac"), ("GigabitEthernet0/0/1", "interface"), ("CUST_A", "string"),
])
def test_classify(value, kind):
    assert classify(value) == kind


def test_parse_skips_separators_and_keeps_tree():
    tree = parse("Building configuration...\n!\ninterface X\n description a  b\n!\nend\n")
    assert flatten(tree) == [(0, "interface X"), (1, "description a  b")]


def test_errors():
    with pytest.raises(InferError):
        infer([])
    with pytest.raises(InferError):
        infer(["!\n", "interface X\n"])


# ------------------------------------------------------------- API and CLI
def test_api_infers_and_applies_edits(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from infratranslate.api import app as app_module
    from infratranslate.api.store import Store

    monkeypatch.setattr(app_module, "store", Store(tmp_path))
    client = TestClient(app_module.app)
    r = client.post("/api/cli-templates", json={"examples": [IOS_A, IOS_B], "name": "sub if!"})
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["name"] == "sub-if" and doc["confidence"] == 1.0
    assert doc["inputs"][0]["vlan"] == 100 and doc["schema"]["variables"]["vlan"]["type"] == "integer"
    r = client.post("/api/cli-templates", json={
        "examples": [IOS_A, IOS_B], "overrides": {"rename": {"vlan": "s_vlan"}}})
    assert "{{ s_vlan }}" in r.json()["template"]
    bad = client.post("/api/cli-templates", json={
        "examples": [IOS_A, IOS_B], "overrides": {"rename": {"vlan": "if"}}})
    assert bad.status_code == 400
    assert client.post("/api/cli-templates", json={"examples": []}).status_code == 400
    assert client.post("/api/cli-templates", json={
        "examples": [IOS_A], "labels": ["a", "b"]}).status_code == 400
    # Stateless: nothing is written to the store.
    assert not any((tmp_path / "jobs").iterdir())


def test_cli_command_writes_outputs(tmp_path):
    import json

    from infratranslate.cli import main

    for name, text in (("acme", XR_A), ("globex", XR_B), ("initech", XR_C)):
        (tmp_path / f"{name}.cfg").write_text(text)
    out = tmp_path / "out"
    rc = main(["cli-to-jinja", *(str(tmp_path / f"{n}.cfg") for n in ("acme", "globex", "initech")),
               "--name", "l3vpn", "--out", str(out)])
    assert rc == 0
    assert (out / "l3vpn.j2").read_text().startswith("interface Bundle-Ether{{ bundle_id }}")
    assert json.loads((out / "l3vpn.inputs" / "globex.json").read_text())["vlan"] == 602
    assert "vlan:" in (out / "l3vpn.vars.yml").read_text()
    assert "3/3 examples reproduced" in (out / "l3vpn.report.md").read_text()
