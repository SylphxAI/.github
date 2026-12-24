#!/usr/bin/env python3
"""DEC-1252/1310: capability slots only; no deploy-time storefront locks."""
import argparse
import collections
import importlib.util
import pathlib
import re
from urllib.parse import quote

# Resolve helpers from the trusted action, not the product checkout.
spec = importlib.util.spec_from_file_location('stack_conformance', pathlib.Path(__file__).with_name('stack_conformance.py'))
stack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stack)

TEST_DIRS = {'tests', 'test', '__tests__', 'fixtures', '__fixtures__', 'testdata'}
TEST_FILE = re.compile(r'^(?:tests?|spec)[_.-]|[_.-](?:tests?|spec)\.')
CONFIG = {'.toml', '.yaml', '.yml', '.json', '.jsonl', '.jsonc', '.sql', '.proto', '.ini',
          '.env', '.conf', '.cfg', '.properties', '.tf', '.tfvars', '.hcl', '.tpl', '.helm'}
SOURCE = stack.model_pins.SOURCE | stack.architecture.SOURCE | CONFIG | {
    '.mts', '.cts', '.kts', '.scala', '.php', '.rb', '.ex', '.exs', '.zsh', '.ps1', '.html', '.xml', '.mdx'}

# Provider-specific namespaces can contain arbitrary (and nested) locators.
# For multi-use namespaces like google/ and meta/ match the model family, not
# OAuth, Ads and Graph routes. Claude Code is a tool, not a model.
MODEL = re.compile(r'''(?<![\w-])(?:
    (?:soniox|fal-ai|elevenlabs)/[a-z0-9]
  | (?:(?:meta|meta-llama|openai|anthropic|google|google-ai|x-ai|xai|mistralai|deepseek|moonshotai|qwen|z-ai|cohere|amazon|black-forest-labs)/)?
    (?:
      (?:muse|gpt|gemini|grok|deepseek|mistral|mixtral|codestral|ministral|magistral|devstral|pixtral|
         llama|qwen|qwq|kimi|glm|doubao|command-r|jamba|gemma|sonar|text-embedding|dall-e|sora|imagen|veo|
         elevenlabs|eleven|flux|kling|seedance)-(?!api-key\b|cli\b|(?:code|coding|token)-plan\b)[a-z0-9]
    | (?:computer-use|omni-moderation|codex|gpt-image|babbage|davinci)-[a-z0-9]
    | chatgpt-\d|(?:gpt|gemini|claude|llama|muse)\.\d
    | claude-(?:\d|opus|sonnet|haiku|fable|mythos|instant|next|latest)
    | whisper-(?:\d|tiny|base|small|medium|large|turbo|latest)
    | (?:tts|phi|nova|yi)-\d|stt-(?:rt-|async-)?v\d|eleven_(?:turbo|flash|multilingual|monolingual|v\d)
    | o[134](?=-|["'`]|\s*$)
    )
  )[\w./:-]*''', re.I | re.X | re.M)
SWITCH = re.compile(r'\b[A-Z][A-Z0-9_]*_(?:PROVIDER_GUARD|KILL_SWITCH)\b')


def scope(path):
    p = pathlib.PurePosixPath(path.lower())
    if TEST_DIRS.intersection(p.parts[:-1]):
        return None
    if (p.name.startswith(('.env.', 'dockerfile', 'containerfile')) or p.name.endswith('.dockerfile')
            or p.name in {'.env', 'makefile', 'procfile'}):
        return '.env'
    if p.suffix in SOURCE and (p.suffix in CONFIG or not TEST_FILE.search(p.name)):
        return p.suffix
    return None


def occurrences(text, suffix):
    if not (SWITCH.search(text) or MODEL.search(text)):
        return
    if suffix in CONFIG:
        clean = stack.model_pins.config_view(text, {'.jsonc': '.json', '.jsonl': '.json'}.get(suffix, suffix))
    else:
        try:
            clean = stack.architecture.source_views(text, suffix)[0]
        except (ValueError, SyntaxError):
            # Older runners may not parse newer Python. Still check its tokens.
            clean = text
    for number, line in enumerate(clean.splitlines(), 1):
        for rule, pattern in [('vendor-model', MODEL), ('storefront-switch', SWITCH)]:
            for match in pattern.finditer(line):
                yield (rule, match.group()), number


def regressions(head, base):
    previous = base.entries() if base else {}
    candidates = {path: suffix for path, entry in head.entries().items()
                  if entry != previous.get(path) and (suffix := scope(path))}
    head._prefetch(candidates)
    if base:
        base._prefetch(candidates)
    for path, suffix in candidates.items():
        entry = head.entries()[path]
        if entry[0] not in stack.REGULAR_FILE_MODES:
            yield f'{quote(path)}: expected a tracked regular file'
            continue
        inherited = collections.Counter()
        if path in previous and previous[path][0] in stack.REGULAR_FILE_MODES:
            inherited.update(key for key, _ in occurrences(base.read_model_source(path), suffix))
        for key, number in occurrences(head.read_model_source(path), suffix):
            if inherited[key]:
                inherited[key] -= 1
            else:
                yield f'{quote(path)}:{number}: {key[0]}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default='.')
    parser.add_argument('--head', default='HEAD')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--base')
    mode.add_argument('--full', action='store_true')
    args = parser.parse_args()
    if not args.full and not args.base:
        parser.error('the event base commit is required')
    if args.base and not stack.has_rev(args.root, args.base):
        stack.fetch_objects(args.root, 'origin', '--quiet', '--depth=1', '--filter=blob:none',
                            refs=(args.base,), failure='portfolio check needs the base commit')
    with stack.Tree(args.root, args.head) as head:
        if args.full:
            errors = list(regressions(head, None))
        else:
            with stack.Tree(args.root, args.base) as base:
                errors = list(regressions(head, base))
    print(f'portfolio capability policy: {args.base or "full"} -> {stack.git(args.root, "rev-parse", args.head).strip()}: {len(errors)} violations')
    for error in errors:
        print(error)
    if errors:
        print('Use Gateway capability slots; remove deploy-time storefront switches (DEC-1252/1310).')
    return int(bool(errors))


if __name__ == '__main__':
    raise SystemExit(main())
