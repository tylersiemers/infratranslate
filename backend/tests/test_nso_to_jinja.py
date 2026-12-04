from pathlib import Path

import jinja2
import pytest

from infratranslate.engine import translate_package, write_outputs
from infratranslate.intent.expr import BoolOp, Cmp, Lit, Path as XPath, Var
from infratranslate.ned.registry import NedRegistry
from infratranslate.nso.python_vars import analyze_python
from infratranslate.nso.xpath import parse_xpath, to_source
from infratranslate.yang.parser import parse
from infratranslate.yang.schema import ModuleSchema

FIX = Path(__file__).parent / "fixtures"
PKG = FIX / "packages" / "demo-svc"


@pytest.fixture(scope="module")
def result():
    return translate_package(PKG, NedRegistry.discover(FIX / "ned"))


def output(result, template):
    [o] = [o for o in result.outputs if o.template == template]
    return o


def render(text, **vars):
    env = jinja2.Environment(trim_blocks=True, undefined=jinja2.StrictUndefined)
    body = env.from_string(text).render(**vars)
    return "\n".join(l for l in body.splitlines() if l.strip())


def finding_rules(result, template):
    return {f.rule for f in result.findings if f.template == template}


# ----------------------------------------------------------------- YANG parser
def test_yang_parser_handles_bare_plus_and_string_concat():
    [mod] = parse('module m { leaf x { type enumeration { enum +; enum -; } '
                  'description "a" + \'b\'; } }')
    leaf = mod.find("leaf")
    assert [e.arg for e in leaf.find("type").find_all("enum")] == ["+", "-"]
    assert leaf.arg_of("description") == "ab"


def test_schema_resolves_groupings_and_typedefs():
    reg = NedRegistry.discover(FIX / "ned")
    mod = reg.get("urn:test:ned")
    ge = mod.walk("interface", "GigabitEthernet")
    assert ge.keys == ["id"]
    assert ge.child("id").base_type() == "string"  # through typedef iface-id
    assert ge.walk("bundle", "id", "id-value").cli("drop-node-name") is True


# ----------------------------------------------------------------------- XPath
@pytest.mark.parametrize("src", [
    "$X='a' or 'b'", "/a/b[c='d']/e", "not(/x='')", "string-length(/a) > 0",
    "$A='x' and not($B='None')",
])
def test_xpath_round_trip(src):
    assert to_source(parse_xpath(src)).replace(" ", "") == src.replace(" ", "")


def test_xpath_or_literal_parses_as_constant_operand():
    e = parse_xpath("$DIRECTION='input' or 'both'")
    assert e == BoolOp("or", Cmp("=", Var("DIRECTION"), Lit("input")), Lit("both"))


# ---------------------------------------------------------------------- Python
def test_python_facts_classify_sources():
    facts = analyze_python(PKG / "python")
    src = {n: s[0] for n, s in facts.sources.items()}
    assert src["INT_TYPE"].kind == "constant" and src["INT_TYPE"].constant == "GigabitEthernet"
    assert src["INT_ID"].kind == "service" and src["INT_ID"].service_path == "/bundle-ethernet/id"
    assert src["POLICY"].constant == "None"  # str(None), as NSO stores it
    assert src["MASK"].kind == "computed"
    assert src["PEER"].service_path == "/neighbor/address"
    assert src["PEER"].loop_over == "/neighbor"
    assert facts.vars_for_template("demo-peer") == {"PEER"}
    assert "PEER" not in facts.vars_for_template("demo-interface")


# --------------------------------------------------------------- CLI rendering
def test_interface_rendering_follows_ned_annotations(result):
    o = output(result, "demo-interface")
    cli = render(o.jinja, int_type="GigabitEthernet", int_id="7", policy="QOS-OUT",
                 direction="Input", service={"description": "core"})
    assert cli.splitlines()[:7] == [
        "interface GigabitEthernet7",           # allow-join-with-key
        " description Uplink core - BE7",       # mixed text + expressions
        " bundle id 7 mode active",             # sequence + drop-node-name
        " lacp period short",                   # drop-node-name container + empty leaf
        " service-policy output QOS-OUT",       # when= satisfied
        " no shutdown",                         # tags=delete in a create template
        "class-map match-any CM_IN",            # prefix-key before the key
    ]
    assert " description Gold traffic" in cli  # break-sequence-commands -> submode
    assert " match qos-group 3" in cli


def test_children_render_in_ned_order_not_template_order(result):
    cli = render(output(result, "demo-interface").jinja, int_type="GigabitEthernet", int_id="7",
                 policy="None", direction="x", service={"description": "d"})
    lines = cli.splitlines()
    assert lines.index(" description Uplink d - BE7") < lines.index(" no shutdown")


def test_when_attribute_and_else_branch(result):
    j = output(result, "demo-interface").jinja
    assert "{% else %}" in j
    cli = render(j, int_type="TenGigE", int_id="7", policy="None", direction="x",
                 service={"description": "d"})
    assert "interface Loopback0" in cli and "GigabitEthernet" not in cli
    cli = render(j, int_type="GigabitEthernet", int_id="7", policy="None", direction="x",
                 service={"description": "d"})
    assert "service-policy" not in cli  # when={not($POLICY='None')} is false


def test_faithful_always_true_condition(result):
    """Rule A: $DIRECTION='input' or 'both' is always true in NSO, so here too."""
    j = output(result, "demo-interface").jinja
    for direction in ("Input", "output", ""):
        cli = render(j, int_type="X", int_id="1", policy="None", direction=direction,
                     service={"description": "d"})
        assert "route-policy RP_IN" in cli and "end-policy" in cli


def test_list_paths_and_leaf_lists(result):
    j = output(result, "demo-bgp").jinja
    svc = {"vrf_name": "CUST1", "route_distinguisher": "65000:1",
           "address_family": [{"af": "IPV4", "IPV4": {"redistribute": ["static"]}}]}
    assert render(j, service=svc).splitlines() == [
        "router bgp 65000",
        " vrf CUST1",
        "  rd 65000:1",
        "  address-family ipv4 unicast",
        "   redistribute static",
    ]
    # No IPV4 entry -> NSO skips the block; a missing leaf -> NSO skips that leaf.
    cli = render(j, service={"vrf_name": "CUST1", "address_family": [{"af": "IPV6"}]})
    assert cli.splitlines() == ["router bgp 65000", " vrf CUST1"]


def test_suppress_mode_list_renders_one_line(result):
    j = output(result, "demo-peer").jinja
    cli = render(j, peer="10.0.0.1", unset_var="65001", service={"vrf_name": "V"})
    assert "  neighbor 10.0.0.1 remote-as 65001" in cli.splitlines()


# -------------------------------------------------------------------- findings
def test_findings(result):
    rules = finding_rules(result, "demo-interface")
    assert "NSO001" in rules  # 'both' always true
    assert "NSO002" in rules  # 'input' vs Python's "Input"
    assert "NSO004" in rules  # comparing with 'None'
    assert "NSO020" in rules  # tags=replace
    nso001 = [f for f in result.findings if f.rule == "NSO001"][0]
    assert nso001.suggestion == "$DIRECTION='input' or $DIRECTION='both'"
    assert "NSO010" in finding_rules(result, "demo-peer")  # $UNSET_VAR never added
    assert "NSO030" in finding_rules(result, "demo-peer")  # applied in a loop


def test_vars_schema(result):
    v = result.vars_schema["variables"]
    assert v["int_id"]["source"] == "service"
    assert v["int_id"]["service_path"] == "/bundle-ethernet/id"
    assert v["direction"]["nso_values"] == ["Input"]
    assert v["unset_var"]["source"] == "unknown"
    fields = result.vars_schema["service"]["fields"]
    assert fields["address_family"]["yang_kind"] == "list"


def test_outputs_parse_and_score(result, tmp_path):
    assert all(o.confidence == 1.0 for o in result.outputs)
    base = write_outputs(result, tmp_path)
    assert (base / "templates" / "demo-interface.test.j2").exists()
    assert (base / "vars.schema.yml").exists() and (base / "REPORT.md").exists()


def test_inline_condition_at_line_end_keeps_newline(result):
    """trim_blocks must not let an inline {% endif %} swallow the line break."""
    cli = render(output(result, "demo-interface").jinja, int_type="GigabitEthernet", int_id="7",
                 policy="None", direction="x", service={"description": "d"})
    assert " bundle id 7 mode active" in cli.splitlines()
    assert " lacp period short" in cli.splitlines()
    # condition false: the optional tail is dropped, the line still ends
    cli = render(output(result, "demo-interface").jinja, int_type="GigabitEthernet", int_id="0",
                 policy="None", direction="x", service={"description": "d"})
    assert " bundle id 0" in cli.splitlines()


@pytest.mark.parametrize("template", ["demo-interface", "demo-bgp", "demo-peer"])
def test_sample_input_renders_meaningful_config(result, template):
    o = output(result, template)
    assert o.sample_error is None
    assert render(o.jinja, **o.sample_input) == o.sample_render.strip()
    assert len(o.sample_render.splitlines()) >= 2


def test_sample_input_values(result):
    iface = output(result, "demo-interface").sample_input
    assert iface["direction"] == "Input"  # Python's constant wins (faithful to NSO)
    assert iface["int_type"] == "GigabitEthernet"
    assert iface["service"]["description"] == "example description"
    bgp = output(result, "demo-bgp").sample_input
    [af] = bgp["service"]["address_family"]
    assert af["af"] == "IPV4" and af["IPV4"]["redistribute"] == ["connected", "static"]
    peer = output(result, "demo-peer").sample_input
    assert peer["unset_var"] == 65000  # typed from the NED leaf it fills (uint32 remote-as)
    assert peer["peer"] == "192.0.2.1"


def test_sample_file_written(result, tmp_path):
    base = write_outputs(result, tmp_path)
    import json
    data = json.loads((base / "templates" / "demo-bgp.test.sample.json").read_text())
    assert "service" in data
