import sys
from pathlib import Path
STYLE = """<style>
.bg{fill:#ffffff}
.t,.th,.ts{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
.t{font-size:14px;fill:#3d3d3a}.th{font-size:14px;font-weight:500;fill:#3d3d3a}.ts{font-size:12px;fill:#5f5e5a}
.arr{fill:none;stroke:#73726c;stroke-width:1.5}.head{fill:none;stroke:#73726c;stroke-width:1.5;stroke-linecap:round;stroke-linejoin:round}
.frame{fill:none;stroke:#b3b3b3;stroke-width:0.5;stroke-dasharray:4 4}
.c-purple>rect{fill:#EEEDFE;stroke:#534AB7}.c-purple>.t,.c-purple>.th{fill:#3C3489}.c-purple>.ts{fill:#534AB7}
.c-gray>rect{fill:#EFEFEF;stroke:#5E5E5E}.c-gray>.t,.c-gray>.th{fill:#444444}.c-gray>.ts{fill:#5E5E5E}
.c-teal>rect{fill:#E1F5EE;stroke:#0F6E56}.c-teal>.t,.c-teal>.th{fill:#085041}.c-teal>.ts{fill:#0F6E56}
.c-amber>rect{fill:#FAEEDA;stroke:#854F0B}.c-amber>.t,.c-amber>.th{fill:#633806}.c-amber>.ts{fill:#854F0B}
@media (prefers-color-scheme: dark){
.bg{fill:#1f1e1d}.t,.th{fill:#e8e6dc}.ts{fill:#b0aea5}.arr,.head{stroke:#9c9a92}.frame{stroke:#5E5E5E}
.c-purple>rect{fill:#3C3489;stroke:#AFA9EC}.c-purple>.t,.c-purple>.th{fill:#EEEDFE}.c-purple>.ts{fill:#CECBF6}
.c-gray>rect{fill:#444444;stroke:#B3B3B3}.c-gray>.t,.c-gray>.th{fill:#EFEFEF}.c-gray>.ts{fill:#D1D1D1}
.c-teal>rect{fill:#085041;stroke:#5DCAA5}.c-teal>.t,.c-teal>.th{fill:#E1F5EE}.c-teal>.ts{fill:#9FE1CB}
.c-amber>rect{fill:#633806;stroke:#EF9F27}.c-amber>.t,.c-amber>.th{fill:#FAEEDA}.c-amber>.ts{fill:#FAC775}
}
</style>"""
DEFS = ('<defs><marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" '
        'orient="auto-start-reverse"><path class="head" d="M2 1L8 5L2 9"/></marker></defs>')
SPECS = {
    "components": (560, "factory-kit components",
                   "An optional launchd agent starts the dispatcher, a plain loop that runs gate and verify scripts and starts one fresh session at a time by role. Planner, scenario writer, senior judge and any step with no pool listed run on Claude. Builders, verifiers and the first judge may run on optional Codex and Vibe worker pools, each inside a locked sandbox that blocks the hidden files, other projects and browser data. Sessions write the product repo and the hidden scenarios dir; the dispatcher keeps its state in .factory."),
    "milestone": (290, "One milestone in factory-kit",
                  "Plan, then hidden scenarios, then build the tickets, then verify with the hidden checks. A pass moves to the next milestone; a fail makes fix tickets that go back to build, up to three rounds, then it waits for you."),
    "ticket": (440, "One ticket: build, gate and escalation",
               "A builder, on Claude or on a worker pool, writes the ticket and a script gate checks owned paths, size and the test; a pass is one commit. A change that is only too big gets one trim. A first fail retries with a stronger model. A second fail goes to a first judge on another worker model, who only gives advice; with no first judge it goes straight to the senior judge. If the next build fails too, or the first judge says drop, the Opus senior judge decides: sharpen, split or drop. A fail after that waits for you. After the commit a script runs every test of the repo; a new red test makes a repair ticket that goes back to build."),
    "launchd": (450, "launchd agent and tracker lifecycle",
                "Your Claude session runs launchd.py install, which copies the skill, writes the plist and loads the launchd agent. The agent starts a wrapper that runs the dispatcher and, when the run is done, removes the plist and the agent. A tracker session that reports blocks on track.py wait, which reads .factory and writes timeline.md and track.json in the logs folder."),
}
HERE = Path(__file__).resolve().parent
out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE
out.mkdir(parents=True, exist_ok=True)
for name, (h, title, desc) in SPECS.items():
    body = (HERE / f"{name}.body").read_text()
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="680" height="{h}" viewBox="0 0 680 {h}" role="img">\n'
           f"<title>{title}</title>\n<desc>{desc}</desc>\n{STYLE}\n{DEFS}\n"
           f'<rect class="bg" x="0" y="0" width="680" height="{h}" rx="12"/>\n{body}</svg>\n')
    (out / f"{name}.svg").write_text(svg)
    print("wrote", out / f"{name}.svg")
