"""Generate target OpenAPI and TypeScript from Pydantic; --check detects drift."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from rail_tracker.contracts import app

ROOT = Path(__file__).resolve().parents[1] / 'contracts'

def ts(schema):
    allowed = {'$ref', 'type', 'title', 'description', 'format', 'default', 'enum', 'const', 'anyOf', 'properties', 'required', 'additionalProperties', 'items', 'prefixItems', 'minItems', 'maxItems', 'minimum', 'maximum', 'exclusiveMinimum', 'minLength', 'maxLength', 'pattern'}
    unknown = set(schema) - allowed
    if unknown: raise ValueError(f'Unsupported schema keywords: {unknown}')
    if '$ref' in schema: return schema['$ref'].split('/')[-1]
    if 'anyOf' in schema: return ' | '.join(ts(x) for x in schema['anyOf'])
    if 'const' in schema: return json.dumps(schema['const'])
    if 'enum' in schema: return ' | '.join(json.dumps(x) for x in schema['enum'])
    kind = schema.get('type')
    if kind == 'object':
        if schema.get('additionalProperties', False) is not False: raise ValueError('unsupported additionalProperties')
        required = schema.get('required', [])
        return '{ ' + ' '.join(f'{json.dumps(k)}{"" if k in required else "?"}: {ts(v)};' for k, v in schema.get('properties', {}).items()) + ' }'
    if kind == 'array':
        if 'prefixItems' in schema: return '[' + ', '.join(ts(x) for x in schema['prefixItems']) + ']'
        return f'Array<{ts(schema["items"])}>'
    if kind in ('string', 'number', 'boolean', 'null'): return kind
    if kind == 'integer': return 'number'
    raise ValueError(f'Unsupported schema: {schema}')

def main():
    spec = app.openapi()
    types = '// Generated from openapi.json; do not edit.\n' + ''.join(f'export type {name} = {ts(s)};\n' for name, s in sorted(spec['components']['schemas'].items()))
    types += '\nexport interface Paths {\n'
    for path, operations in sorted(spec['paths'].items()):
        types += f'  {json.dumps(path)}: {{\n'
        for method, op in sorted(operations.items()):
            params = op.get('parameters', [])
            param_type = '{ ' + ' '.join(f'{json.dumps(p["name"])}{"" if p.get("required") else "?"}: {ts(p["schema"])};' for p in params) + ' }'
            body = op.get('requestBody', {}).get('content', {}).get('application/json', {}).get('schema')
            responses = '{ ' + ' '.join(f'{json.dumps(code)}: {ts(response["content"]["application/json"]["schema"]) if "application/json" in response.get("content", {}) else "void"};' for code, response in sorted(op['responses'].items())) + ' }'
            types += f'    {method}: {{ parameters: {param_type}; body: {ts(body) if body else "never"}; responses: {responses} }};\n'
        types += '  };\n'
    types += '}\n'
    outputs = {'openapi.json': json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + '\n', 'api.ts': types}
    ROOT.mkdir(exist_ok=True)
    for name, contents in outputs.items():
        path = ROOT / name
        if '--check' in sys.argv:
            if not path.exists() or path.read_text(encoding='utf-8') != contents: raise SystemExit(f'Out of date: {path}')
        else: path.write_text(contents, encoding='utf-8', newline='\n')
if __name__ == '__main__': main()
