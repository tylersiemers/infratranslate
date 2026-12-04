# Architecture: NSO template → Jinja2 slice

## Pipeline

```
templates/*.xml ─ nso/template.py ─► instance tree ─ ned/cli_builder.py ─► CLI intent ─ generators/jinja_cli.py ─► .j2
  (lxml, keeps <?if?> PIs)          (guards + expr IR)  (NED YANG annotations)  (Line tree)   (+ jinja_expr.py)
python/*.py ─ nso/python_vars.py (ast, never executed) ─► variable sources ─► vars.schema.yml, lint
src/yang ─ nso/service_model.py ─► service schema (list / leaf-list shape of /paths)
```

Generators only read the intent model (`intent/model.py`, `intent/expr.py`).
They never see template XML, so another generator (NETCONF XML, Ansible
resource modules) can reuse the same intent.

| Module | Role |
|---|---|
| `yang/parser.py` | Tolerant YANG statement parser; keeps `tailf:*` extensions as data, needs no imports |
| `yang/schema.py` | Lazy schema tree: grouping/uses, refine, typedefs, choice/case transparency |
| `ned/registry.py` | Finds bring-your-own NED YANG by namespace |
| `ned/cli_builder.py` | Template elements + NED annotations → `Line` tree, NED schema order |
| `nso/xpath.py` | Parser for the NSO XPath subset → expression IR |
| `nso/template.py` | Template XML → instance tree with cumulative guards |
| `nso/python_vars.py` | `vars.add()` / `template.apply()` analysis |
| `nso/lint.py` | Findings: where NSO behavior likely differs from intent |
| `generators/jinja_expr.py` | IR → Jinja expressions with XPath semantics |
| `generators/jinja_cli.py` | `Line` tree → Jinja text, if/elif/else merging |
| `engine.py`, `cli.py` | Package orchestration, outputs, command line |

## Agreed rules

- **A. Faithful to NSO.** Output does what NSO does, even when the template is
  buggy (`{$DIRECTION='input' or 'both'}` is always true). Findings flag it
  with a suggested fix; nothing changes behavior silently.
- **B. Naming.** `$BUNDLE_ID` → `{{ bundle_id }}`. Service paths live under
  one dict: `/bundle-ethernet/id` → `{{ service.bundle_ethernet.id }}`.
- **C. Python-computed values** become plain input variables; `vars.schema.yml`
  shows the Python that computed them.
- **Bring your own NED.** Cisco NED YANG is never bundled or committed.

## NSO semantics preserved

| NSO | Jinja output |
|---|---|
| Children sent in NED schema order | rendered in schema order, not template order |
| `{/path}` value that selects nothing skips the node | `{% if service.x is defined %}` guard |
| XPath `=` on a missing node is false | existence checked before comparing |
| node-set comparison is "any value matches" | `'v' in (… \| list)` over list/leaf-list values |
| variables are strings (`str(None)` = `'None'`) | `(var \| string) == '…'` |
| `tags="delete"` inside a create template | `no <command>` |
| `tags="replace"` | finding NSO020: needs a replace-capable push |
| untranslatable expression | `UNTRANSLATED_n` undefined variable: rendering fails loudly |

## NED annotations

Rendered: drop-node-name, no-keyword, add-mode, suppress-mode, compact-syntax,
sequence-commands, break-sequence-commands, prefix-key, allow-join-with-key,
expose-key-name, hide-in-submode, flat-list-syntax, boolean-no,
no-value-on-delete, exit-command, alt-name.

Parse-only and diff-only annotations are listed in `ned/cli_builder.py` and
do not change rendered config. Any other `cli-*` annotation on a rendered node
lowers that line's confidence to 85% and is listed in finding NED020.

## Confidence vs findings

*Confidence* measures translation fidelity: how sure we are the Jinja does
what NSO does. *Findings* measure template quality. A faithful translation of
a buggy template scores high confidence and carries high-severity findings.

## Sample inputs

`generators/sample_input.py` builds one JSON input per generated template, so
it can be rendered straight away. Each variable takes the first of:

1. the constant the service Python passes to NSO, when every source is a
   constant (non-empty preferred)
2. a value that makes a template condition true (polarity-aware through
   `not`/`and`/`or`)
3. a value matching a recognised Python computation (`split('/')`)
4. a placeholder typed from the service YANG leaf it comes from, then from the
   NED leaf it fills (ints, enums, booleans)
5. a name heuristic using documentation ranges (`192.0.2.1`, `2001:db8::1`,
   `65000:1`)

Service paths become a nested dict, with list entries built from predicates
and keys. The engine renders every sample with `StrictUndefined`:

- **GEN002** (low): the sample does not render; the error is kept.
- **GEN003** (medium): with NSO's real constant values the template renders no
  configuration. This usually points to a template bug, such as a case
  mismatch between Python and the template.

## Known gaps (next)

- `<?foreach?>`, `<?set?>`, context-switching PIs (none in current samples)
- Unmodeled annotations seen in real data: cli-flatten-container,
  cli-list-syntax, cli-no-name-on-delete, cli-full-no
- Long node-set conditions are correct but verbose; hoisting into `{% set %}`
- Golden test: compare against NSO `commit dry-run outformat native`
