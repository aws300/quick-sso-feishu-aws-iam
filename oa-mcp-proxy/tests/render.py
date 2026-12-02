"""Evaluate oa-mcp-proxy/template.yaml for given parameters, the way CloudFormation does for the parts
the proxy configuration uses (Ref, Fn::If, Fn::Sub, Fn::Select, Fn::Split, Fn::Join, Fn::FindInMap,
Fn::ToJsonString, conditions, AWS::NoValue).

    from render import Template
    tpl = Template()                                  # oa-mcp-proxy/template.yaml
    args = tpl.envoy_command(CustomerId="acme")       # the container Command, as ECS gets it
    config = tpl.envoy_config(CustomerId="acme")      # the --config-yaml value, parsed

References to resources (Ref, Fn::GetAtt) become "<Name>" / "<Name.Attribute>" placeholders.
"""
import json
import re
from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "template.yaml"
NO_VALUE = object()
PSEUDO = {"AWS::Region": "us-west-2", "AWS::AccountId": "111122223333", "AWS::Partition": "aws",
          "AWS::StackName": "oa-mcp-proxy", "AWS::URLSuffix": "amazonaws.com"}


class _Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    if suffix == "GetAtt" and isinstance(value, str):
        value = value.split(".", 1)
    return {suffix if suffix in ("Ref", "Condition") else "Fn::" + suffix: value}


_Loader.add_multi_constructor("!", _tag)


def load(path=TEMPLATE):
    return yaml.load(Path(path).read_text(), Loader=_Loader)


class Template:
    def __init__(self, path=TEMPLATE):
        self.doc = load(path)

    # ----------------------------------------------------------------------------------------
    def params(self, **overrides):
        values = {name: str(p.get("Default", "")) for name, p in self.doc["Parameters"].items()}
        unknown = set(overrides) - set(values)
        if unknown:
            raise KeyError(f"unknown parameters: {sorted(unknown)}")
        values.update({k: str(v) for k, v in overrides.items()})
        return values

    def resolve(self, node, **overrides):
        ctx = _Context(self.doc, self.params(**overrides))
        return ctx.resolve(node)

    def envoy_command(self, **overrides):
        container = self.doc["Resources"]["ProxyTaskDefinition"]["Properties"]["ContainerDefinitions"][0]
        return self.resolve(container["Command"], **overrides)

    def envoy_config(self, **overrides):
        args = self.envoy_command(**overrides)
        return json.loads(args[args.index("--config-yaml") + 1])

    def condition(self, name, **overrides):
        return _Context(self.doc, self.params(**overrides)).condition(name)


class _Context:
    def __init__(self, doc, params):
        self.doc, self.params, self.cache = doc, params, {}

    def condition(self, name):
        if name not in self.cache:
            self.cache[name] = self.truth(self.doc["Conditions"][name])
        return self.cache[name]

    def truth(self, node):
        (fn, arg), = node.items()
        if fn == "Fn::Equals":
            return self.resolve(arg[0]) == self.resolve(arg[1])
        if fn == "Fn::Not":
            return not self.truth(arg[0])
        if fn == "Fn::And":
            return all(self.truth(a) for a in arg)
        if fn == "Fn::Or":
            return any(self.truth(a) for a in arg)
        if fn == "Condition":
            return self.condition(arg)
        raise ValueError(f"not a condition: {node}")

    def ref(self, name):
        if name == "AWS::NoValue":
            return NO_VALUE
        if name in self.params:
            return self.params[name]
        if name in PSEUDO:
            return PSEUDO[name]
        return f"<{name}>"  # a resource

    def sub(self, text, variables):
        def one(match):
            key = match.group(1)
            if key.startswith("!"):
                return "${" + key[1:] + "}"
            if key in variables:
                return str(variables[key])
            if "." in key:
                return f"<{key}>"
            return str(self.ref(key))
        return re.sub(r"\$\{([^}]+)\}", one, text)

    def resolve(self, node):
        if isinstance(node, list):
            return [v for v in (self.resolve(i) for i in node) if v is not NO_VALUE]
        if not isinstance(node, dict):
            return node
        if len(node) == 1:
            (fn, arg), = node.items()
            if fn == "Ref":
                return self.ref(arg)
            if fn == "Fn::GetAtt":
                return f"<{'.'.join(arg)}>"
            if fn == "Fn::If":
                return self.resolve(arg[1] if self.condition(arg[0]) else arg[2])
            if fn == "Fn::Sub":
                if isinstance(arg, str):
                    return self.sub(arg, {})
                return self.sub(arg[0], {k: self.resolve(v) for k, v in arg[1].items()})
            if fn == "Fn::Select":
                return self.resolve(arg[1])[int(self.resolve(arg[0]))]
            if fn == "Fn::Split":
                return self.resolve(arg[1]).split(arg[0])
            if fn == "Fn::Join":
                return arg[0].join(str(v) for v in self.resolve(arg[1]))
            if fn == "Fn::FindInMap":
                top, second, third = (self.resolve(a) for a in arg)
                return self.doc["Mappings"][top][second][third]
            if fn == "Fn::ToJsonString":
                return json.dumps(self.resolve(arg), separators=(",", ":"))
            if fn.startswith("Fn::") or fn == "Condition":
                raise NotImplementedError(fn)
        out = {}
        for key, value in node.items():
            value = self.resolve(value)
            if value is not NO_VALUE:
                out[key] = value
        return out
