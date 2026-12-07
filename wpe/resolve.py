"""LinkedIn resolution, engine3's way (user, 7 Dec): Sales Navigator, Apollo (firm domain known),
outbound.dev, fuseai, tried in order until one gives a link for the same name; every link found is
checked with everyinfra person_profile and kept only if that profile is the named person.
Runs after the Opus filter, only on the people it kept (user, 7 Dec)."""
from .extract import linkedin_profile, norm_name, people
from .io import append_jsonl
from .steps.step1_intake import RESOLVE, VERIFY, tools_for
from .steps.step2_source import fill_input
from .toolstats import order_tools


def _strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _strings(v)


class Resolver:
    def __init__(self, caller, intake, tool_stats, flags_path):
        self.caller, self.flags = caller, flags_path
        self.resolvers = order_tools(tools_for(RESOLVE, intake), tool_stats)
        self.verifiers = tools_for(VERIFY, intake)

    def verified(self, inv_id, li, name):
        """The found profile's own name must be the person's. No verify tool or no reply: kept."""
        for spec in self.verifiers:
            inp = fill_input(spec, {"linkedin_url": li})
            if inp is None:
                continue
            reply = self.caller.call(inv_id, spec["tool"], inp, spec["price"])
            if not reply:
                return True
            top = next((n for n, _, _ in people(reply.get("output")) if n), None)
            return top is None or norm_name(top) == norm_name(name)
        return True

    def resolve(self, inv_id, inv, name, company=None, domain=None):
        nm = name.split()
        fields = dict(inv, person=name, person_first=nm[0] if nm else "", person_last=nm[-1] if len(nm) > 1 else "")
        if company:
            fields["person_company"] = company
        if domain:
            fields["person_domain"] = domain
        for spec in self.resolvers:
            inp = fill_input(spec, fields)
            if inp is None:
                continue
            reply = self.caller.call(inv_id, spec["tool"], inp, spec["price"])
            li = None
            if reply:
                for cand, cand_li, _ in people(reply.get("output")):
                    if cand_li and norm_name(cand) == norm_name(name):
                        li = cand_li
                        break
                if not li:
                    li = next((linkedin_profile(v) for v in _strings(reply.get("output")) if linkedin_profile(v)), None)
            if li and not self.verified(inv_id, li, name):
                append_jsonl(self.flags, {"investor": inv_id, "name": name, "tool": spec["tool"], "link": li,
                                          "flag": "found link is a different person: next tool tried"})
                li = None
            if li:
                return li, spec["tool"]
        return None, None
