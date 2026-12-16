"""Render data-only historical print operands with Go's own fmt package."""

import json
import os
import subprocess
from base64 import b64decode, b64encode
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory


@cache
def _renderer():
    directory = TemporaryDirectory(prefix='eviweave-go-fmt-')
    work = Path(directory.name)
    helper = Path(__file__).with_name('render_go_fmt.go')
    env = {**os.environ, 'GOCACHE': os.environ.get('GOCACHE', str(work / 'cache'))}
    subprocess.run(['go', 'build', '-o', work / 'render', helper], cwd=work, env=env, check=True)
    return directory


def render_outputs(requests):
    """Render (Print/Println/Printf, format or None, string/int/bytes operands)."""
    batch = []
    for method, template, values in requests:
        args = []
        for value in values:
            if isinstance(value, bytes):
                args.append({'Bytes': b64encode(value).decode()})
            elif type(value) is int:
                args.append({'Int': value})
            elif isinstance(value, str):
                args.append({'String': value})
            else:
                raise TypeError(type(value))
        batch.append({'Method': method, 'Format': template, 'Args': args})
    if not batch:
        return []
    output = subprocess.run([Path(_renderer().name) / 'render'], input=json.dumps(batch).encode(),
                            stdout=subprocess.PIPE, check=True).stdout
    return [b64decode(value) for value in json.loads(output)]
