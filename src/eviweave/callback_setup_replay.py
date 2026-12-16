"""Attribute named Mocha setup outcomes to the executed version of a test file."""

import json
import posixpath
import re
from collections import defaultdict
from functools import cache

from .anchors import JS_REGISTRATION_TOKEN
from .blobs import BlobStore
from .invocations import ANSI
from .js_public_identity import SUFFIXES
from .test_units import discover


def _runner_args(argv):
    # Use the actual test executable, not an npm/npx or shell wrapper.
    if argv and posixpath.basename(argv[0]) in {'node', 'nodejs'}:
        argv = argv[1:]
    if argv and posixpath.basename(argv[0]) in {'mocha', '_mocha'}:
        return argv[1:]
    return None


def _spec_outcome(lines, exit_code, suite, test_name, path, cwd, setup_ranges, single_file):
    summaries = [(i, int(m[1])) for i, line in enumerate(lines)
                 if (m := re.fullmatch(r'  (\d+) passing \([^)]+\)', line))]
    if len(summaries) != 1:
        return None
    end, count = summaries[0]
    totals = [int(m[1]) for line in lines[end + 1:] if (m := re.fullmatch(r'  (\d+) failing', line))]
    if len(totals) > 1 or exit_code != (totals[0] if totals else 0):
        return None
    progress = lines[:end]
    if sum(bool(re.match(r'^ +[✔✓] ', line)) for line in progress) != count:
        return None
    failed = list(range(1, exit_code + 1))
    if [int(m[1]) for line in progress if (m := re.match(r'^ +(\d+)\) ', line))] != failed:
        return None
    details = [(end + 1 + i, m) for i, line in enumerate(lines[end + 1:])
               if (m := re.fullmatch(r'  (\d+)\) (.+)', line))]
    if [int(m[1]) for _, m in details] != failed:
        return None
    # A passed spec line carries suite titles and a checkmark, but no path.
    # Accept it only when the runner had exactly the queried test file as input.
    stack = {}
    passed = named_progress = named_failures = setup_failures = 0
    for line in progress:
        title = line.lstrip(' ')
        depth, odd = divmod(len(line) - len(title), 2)
        if not depth or odd or not title:
            stack.clear()
            continue
        stack = {k: name for k, name in stack.items() if k < depth}
        if depth == len(suite) + 1 and tuple(stack.get(k) for k in range(1, depth)) == suite:
            if re.fullmatch(r'[✔✓] ' + re.escape(test_name) + r'(?: \(\d+ms\))?', title):
                passed += 1
                named_progress += 1
            elif (title == '- ' + test_name or re.fullmatch(r'\d+\) (?:".+?" hook for "'
                                                           + re.escape(test_name) + '"|' + re.escape(test_name) + ')', title)):
                named_progress += 1
        stack[depth] = title

    # Mocha's numbered failure detail repeats the entire suite and test name.
    # The summary above it and a later test's stack cannot supply its location.
    for j, (start, heading) in enumerate(details):
        if not suite or heading[2] != suite[0]:
            continue
        stop = details[j + 1][0] if j + 1 < len(details) else len(lines)
        block = [line.strip() for line in lines[start + 1:stop]]
        n = len(suite) - 1
        if tuple(block[:n]) != suite[1:] or len(block) <= n:
            continue
        if block[n] == test_name + ':' or re.fullmatch(r'".+?" hook for "' + re.escape(test_name) + '":', block[n]):
            named_failures += 1
        if block[n] not in {f'"before each" hook for "{test_name}":', f'"before all" hook for "{test_name}":'}:
            continue
        for line in block[n + 1:]:
            frame = re.fullmatch(r'at (?:.*? \()?([^()]+):(\d+):\d+\)?', line)
            if frame and posixpath.normpath(posixpath.join(cwd, frame[1])) == path:
                if any(lo <= int(frame[2]) <= hi for lo, hi in setup_ranges):
                    setup_failures += 1
                break
    if named_progress != 1:
        return None
    if single_file and passed == 1 and not named_failures:
        return 'observed'
    if named_failures == setup_failures == 1 and not passed:
        return 'setup_failed'
    return None


def runner_setup_outcomes(executions, replay_directory):
    """Look up a retained test's before-hook lines (one-based and inclusive)."""
    @cache
    def could_supply_tests(blob_dir, path, digest):
        try:
            raw = BlobStore(blob_dir).read(digest)
        except FileNotFoundError:
            return True
        if not JS_REGISTRATION_TOKEN.search(raw):
            return False
        parsed = discover(path, raw)
        if parsed['status'] != 'parsed' or parsed['units']:
            return True
        # Unknown callbacks on locally named objects also occur in ordinary
        # modules. A direct or modified Mocha registration can supply a test.
        return any(re.match(rb'(?:it|test|specify|suite|context|describe)(?:\s*\.\s*(?:skip|only|todo))*\s*\(',
                            raw[lo:hi]) for lo, hi in parsed['unknown_ranges'].values())

    @cache
    def reports(action):
        call = replay_directory / 'runtime/calls' / action
        result = call / 'result.json'
        if not result.is_file():
            return {}
        result = json.loads(result.read_bytes())
        if result['status'] != 'completed' or result['timed_out']:
            return {}
        trace = call / result['trace'] / 'events.jsonl'
        if not trace.is_file():
            return {}
        store = BlobStore(trace.parent / 'blobs')
        buffers = defaultdict(bytearray)
        modules = defaultdict(set)
        pids, exits, incomplete = {}, {}, set()
        count = 0
        with trace.open() as events:
            for line in events:
                row = json.loads(line)
                count += 1
                ref = f"{action}:{row['execution']}"
                if row['kind'] == 'exec' and ref in executions and _runner_args(row['argv']) is not None:
                    pids[ref] = row['pid']
                if ref not in pids:
                    continue
                if row['kind'] == 'exit' and row['pid'] == pids[ref]:
                    exits[ref] = row['returncode']
                if row['kind'] == 'unresolved_io' and row['descriptor'] == 1:
                    incomplete.add(ref)
                if row['kind'] in {'read', 'mapped'} and row['version']['path'].endswith(SUFFIXES):
                    version = row['version']
                    if row['kind'] == 'read' and row['binding'] != 'matches_read_bytes':
                        incomplete.add(ref)
                    modules[ref].add((version['path'], version['sha256']))
                if row['kind'] == 'stream_write' and row['descriptor'] == 1:
                    if row['pid'] != pids[ref]:
                        incomplete.add(ref)
                        continue
                    try:
                        data = store.read(row['data'])
                    except FileNotFoundError:
                        incomplete.add(ref)
                        continue
                    buffers[ref].extend(data)
        if count != result['trace_events']:
            return {}
        return {ref: (ANSI.sub('', buffers[ref].decode(errors='replace')).splitlines(), code,
                      modules[ref], store.directory.resolve())
                for ref, code in exits.items() if ref not in incomplete and code >= 0}

    def outcome(program, suite, test_name, setup_ranges):
        actions = set()
        statuses = []
        for ref in program['execution_refs']:
            execution = executions[ref]
            actions.add(execution['action'])
            args = _runner_args(execution['argv'])
            bindings = [b for b in execution['input_bindings'] if b['path'] == program['path']]
            status = None
            if (args is not None and bindings and {b['sha256'] for b in bindings} == {program['sha256']}
                    and any(b['read_events'] for b in bindings)):
                cwd = execution['cwd']
                single_file = len(args) == 1 and posixpath.normpath(posixpath.join(cwd, args[0])) == program['path']
                report = reports(execution['action']).get(ref)
                if report:
                    lines, code, modules, blob_dir = report
                    status = _spec_outcome(lines, code, suite, test_name, program['path'], cwd, setup_ranges, single_file)
                    if status == 'observed':
                        target = program['path'], program['sha256']
                        if target not in modules or any(could_supply_tests(blob_dir, *m) for m in modules - {target}):
                            status = None
            statuses.append(status)
        if 'observed' in statuses:
            return 'observed'
        if statuses and actions == set(program['execution_actions']) and all(s == 'setup_failed' for s in statuses):
            return 'setup_failed'
        return None

    return outcome
