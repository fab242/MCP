#!/usr/bin/env python3
"""Offline-only structural validation; NEVER verifies signatures or installs files."""

import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator

SCHEMA = Path(__file__).resolve().parents[1] / 'schemas' / 'release-manifest-v1.schema.json'
MAX_INPUT_BYTES = 1024 * 1024


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def read_json(path):
    path = Path(path)
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError('JSON exceeds the 1 MiB limit')
    with path.open(encoding='utf-8') as stream:
        return json.load(stream, object_pairs_hook=reject_duplicate_keys)


def validate_manifest(document, schema):
    Draft202012Validator.check_schema(schema)
    return sorted(Draft202012Validator(schema).iter_errors(document), key=lambda error: (list(map(str, error.absolute_path)), error.message))


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print('usage: validate_release_manifest.py MANIFEST.json', file=sys.stderr)
        return 2
    try:
        schema = read_json(SCHEMA)
        document = read_json(args[0])
        errors = validate_manifest(document, schema)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
        print(f'invalid input: {error}', file=sys.stderr)
        return 2
    if errors:
        for error in errors:
            location = '/'.join(map(str, error.absolute_path)) or '<root>'
            print(f'{location}: {error.message}', file=sys.stderr)
        return 1
    print('schema-valid (NOT signature-verified; NOT authorized for installation)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
