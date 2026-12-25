"""Bind full workflow lint to the registry shipped with this action, not the caller."""

import json
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[3]


def enforce(repository: str, summary: str) -> None:
    policy = json.loads((ROOT / 'policy/agent-native-standards.json').read_text(encoding='utf-8'))
    owner = repository.partition('/')[0].casefold()
    if owner not in {org.casefold() for org in policy['organizations']}:
        return
    skills = policy['skills']
    verification = policy['verification']
    speed = verification['two_speed_ci']
    if (policy['status'] != 'active' or len(skills) != 9 or len({s['id'] for s in skills}) != 9
            or not all(s['trigger'].strip() for s in skills)):
        raise ValueError('Expected nine active Agent-Native skill routes')

    url = 'https://github.com/SylphxAI/.github/blob/main/' + policy['owner_doc']
    budget = f"{speed['fast_merge_path_operator']}{speed['fast_merge_path_budget_minutes']}m"
    title = (f"[Agent-Native]({url}) · {verification['anti_bloat_ratio']} · "
             f"`{budget}` CAS + async chaos · zero skipped required checks")
    print(title)
    if summary:
        with open(summary, 'a', encoding='utf-8') as out:
            print(f'### {title}\n', file=out)
            for skill in skills:
                print(f"- `{skill['id']}` — {skill['trigger']}", file=out)

    # A Git pathspec checks only the index, never untracked local scratch work.
    scratch = verification['ephemeral_catching_tests']
    if subprocess.check_output(['git', 'ls-files', '-z', '--', f':(glob,icase)**/{scratch}/**']):
        raise ValueError(f'{scratch}/ is ephemeral: keep spec-derived catching tests out of Git')
