// The browser's .casals-assets.json must be the CLI's, byte for byte. The two golden files beside the fixture
// folders were written by casals_cli/ic_assets.py's properties_file on those folders; tests/unit/
// test_asset_properties_fixture.py checks that the CLI still writes them.
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import {
  globMatch,
  json5ToJson,
  PolicyError,
  POLICY_FILE,
  propertiesFileText,
  propertiesFor,
  pyJsonLoads,
  resolvedHeaderNames,
  rulesFrom,
} from './assetProperties.ts';

const FIXTURES = join(fileURLToPath(new URL('.', import.meta.url)), 'fixtures');

function folder(name: string): { path: string; bytes: Uint8Array }[] {
  const root = join(FIXTURES, name);
  const out: { path: string; bytes: Uint8Array }[] = [];
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir)) {
      const full = join(dir, entry);
      if (statSync(full).isDirectory()) walk(full);
      else out.push({ path: relative(root, full).split('\\').join('/'), bytes: new Uint8Array(readFileSync(full)) });
    }
  };
  walk(root);
  return out;
}

const golden = (name: string) => readFileSync(join(FIXTURES, `${name}.casals-assets.json`), 'utf-8');

for (const name of ['bundle-with-policy', 'bundle-json5-forms']) {
  test(`${name}: the browser writes the CLI's .casals-assets.json, byte for byte`, () => {
    const text = propertiesFileText(folder(name));
    assert.ok(text !== null);
    assert.equal(Buffer.from(text, 'utf-8').toString('hex'), Buffer.from(golden(name), 'utf-8').toString('hex'));
  });
}

test("the Casals UI's own policy gives index.html its security headers", () => {
  const names = resolvedHeaderNames(propertiesFileText(folder('bundle-with-policy'))!)['/index.html'];
  for (const h of ['Content-Security-Policy', 'X-Frame-Options', 'Permissions-Policy', 'Strict-Transport-Security']) {
    assert.ok(names.includes(h), h);
  }
});

test('a bundle with no policy has no properties file', () => {
  assert.equal(propertiesFileText(folder('bundle-with-policy').filter((f) => f.path !== POLICY_FILE)), null);
});

test('a policy whose rules fit no file gives an empty object, as the CLI does', () => {
  const policy = new TextEncoder().encode('[{"match": "nothing", "headers": {"X": "y"}}]');
  assert.equal(propertiesFileText([{ path: POLICY_FILE, bytes: policy }, { path: 'index.html', bytes: new Uint8Array() }]), '{}');
});

test('what this port cannot write as Python would is refused, not guessed', () => {
  for (const policy of [
    '[{"match": "**/*", "headers": {"X-Ratio": 1.5}}]',
    '[{"match": "**/*", "headers": {"X-List": ["a"]}}]',
    '[{"match": ["**/*"], "headers": {"X": "y"}}]',
    '[{"match": "**/*", "headers": {"X": "\\ud800"}}]',
    '[{"match": "**/*" "headers": {}}]',
  ]) {
    assert.throws(
      () => propertiesFileText([{ path: POLICY_FILE, bytes: new TextEncoder().encode(policy) }, { path: 'index.html', bytes: new Uint8Array() }]),
      PolicyError,
      policy,
    );
  }
  assert.throws(() => propertiesFileText([{ path: POLICY_FILE, bytes: new Uint8Array([0xff]) }]), PolicyError);
});

test('JSON5 forms become the JSON the CLI parses', () => {
  // casals_cli/ic_assets.py parse_json5 gives [{'a': 'x', 'b': 1}] for this text.
  assert.equal(json5ToJson("[{a: 'x', b: 1,}, // c\n]"), '[{"a": "x", "b": 1} \n]');
  assert.deepEqual(pyJsonLoads(json5ToJson("[{a: 'x', b: 1,}, // c\n]")), [new Map<string, unknown>([['a', 'x'], ['b', 1n]])]);
  assert.deepEqual(pyJsonLoads('{"a": 1, "b": 2, "a": 3}'), new Map<string, unknown>([['a', 3n], ['b', 2n]]));
});

test('globs as dfx uses them', () => {
  assert.ok(globMatch('**/*', '/a/b/c.js'));
  assert.ok(globMatch('*.js', 'x.js') && !globMatch('*.js', 'a/x.js'));
  assert.ok(globMatch('a/?.js', 'a/c.js') && !globMatch('a/?.js', 'a/cd.js'));
  assert.ok(globMatch('img/[!a-c]*', 'img/zebra.png') && !globMatch('img/[!a-c]*', 'img/apple.png'));
  assert.ok(globMatch('**/*.{html,htm}', 'a/page.htm'));
});

test('later rules win per header, and a standard policy adds dfx headers', () => {
  const rules = rulesFrom('[{"match": "**/*", "security_policy": "standard"}, {"match": "index.html", "headers": {"X-Frame-Options": "SAMEORIGIN"}}]');
  const p = propertiesFor('/index.html', rules);
  assert.equal(p.headers!.get('X-Frame-Options'), 'SAMEORIGIN');
  assert.ok(p.headers!.has('Content-Security-Policy'));
});
