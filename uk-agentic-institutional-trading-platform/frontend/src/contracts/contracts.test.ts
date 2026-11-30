// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import Ajv2020 from 'ajv/dist/2020';
import type { ValidateFunction } from 'ajv/dist/2020';
import addFormats from 'ajv-formats';
import { describe, expect, it } from 'vitest';

/**
 * Contract test: the JSON Schemas in <repo>/contracts are the wire contract the terminal renders.
 * Every valid example must validate, and every invalid example marked layer "schema" must fail.
 * Examples marked layer "semantic" are enforced by the backend only; here they just have to parse.
 */
const here = dirname(fileURLToPath(import.meta.url));
const contractsDir = resolve(here, '../../../contracts');
const schemaDir = join(contractsDir, 'schemas');
const validDir = join(contractsDir, 'examples', 'valid');
const invalidDir = join(contractsDir, 'examples', 'invalid');

interface Example {
  contract: string;
  document: unknown;
  name?: string;
  layer?: string;
  reason?: string;
}

function readJson<T>(path: string): T {
  return JSON.parse(readFileSync(path, 'utf8')) as T;
}

function jsonFiles(dir: string): string[] {
  return readdirSync(dir).filter((f) => f.endsWith('.json')).sort();
}

// `strict: false` tolerates the schemas' `x-schema-version` annotation; validation itself is unchanged.
const ajv = new Ajv2020({ allErrors: true, strict: false });
addFormats(ajv);
const compiled = new Map<string, ValidateFunction>();

function validatorFor(contract: string): ValidateFunction {
  let validate = compiled.get(contract);
  if (!validate) {
    validate = ajv.compile(readJson<object>(join(schemaDir, `${contract}.schema.json`)));
    compiled.set(contract, validate);
  }
  return validate;
}

const validFiles = jsonFiles(validDir);
const invalidFiles = jsonFiles(invalidDir);

describe('contract schemas', () => {
  it('finds the schemas and examples in the repository', () => {
    expect(jsonFiles(schemaDir).length).toBeGreaterThan(0);
    expect(validFiles.length).toBeGreaterThan(0);
    expect(invalidFiles.length).toBeGreaterThan(0);
  });

  it.each(jsonFiles(schemaDir))('%s compiles as JSON Schema 2020-12', (file) => {
    const schema = readJson<{ $schema?: string }>(join(schemaDir, file));
    expect(schema.$schema).toBe('https://json-schema.org/draft/2020-12/schema');
    expect(() => validatorFor(file.replace(/\.schema\.json$/, ''))).not.toThrow();
  });

  it.each(validFiles)('valid example %s validates against its schema', (file) => {
    const example = readJson<Example>(join(validDir, file));
    const validate = validatorFor(example.contract);
    const ok = validate(example.document);
    expect(validate.errors ?? []).toEqual([]);
    expect(ok).toBe(true);
  });

  it.each(invalidFiles)('invalid example %s is handled according to its layer', (file) => {
    const example = readJson<Example>(join(invalidDir, file));
    expect(typeof example.contract).toBe('string');
    expect(['schema', 'semantic']).toContain(example.layer);
    if (example.layer === 'schema') {
      const validate = validatorFor(example.contract);
      expect(validate(example.document), `${file} must be rejected by ${example.contract}.schema.json (${example.reason ?? ''})`).toBe(false);
      expect(validate.errors?.length ?? 0).toBeGreaterThan(0);
    }
    // layer "semantic": enforced by the backend's models, not by JSON Schema. Parsing is all that is asserted.
  });

  it('covers at least one schema-layer rejection', () => {
    const schemaLayer = invalidFiles.filter((file) => readJson<Example>(join(invalidDir, file)).layer === 'schema');
    expect(schemaLayer.length).toBeGreaterThan(0);
  });
});
