import {build} from 'esbuild';
import {readFile, writeFile, readdir, mkdir, copyFile, unlink} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));
const dist = path.resolve(root, '../dist');
const result = await build({
  absWorkingDir: root,
  entryPoints: ['host.mjs'],
  outfile: path.join(dist, 'dsh-host.cjs'),
  platform: 'node', target: 'node24', format: 'cjs', bundle: true, metafile: true,
  plugins: [{
    name: 'inline-upstream-package-metadata',
    setup(builder) {
      builder.onLoad({filter: /[\\/]dsh-llm[\\/]lib[\\/]index\.js$/}, async ({path: source}) => {
        // Upstream reads its version relative to its unbundled module. Bundle the exact same JSON.
        const code = await readFile(source, 'utf8');
        const lookup = 'createRequire(import.meta.url)("../package.json")';
        if (!code.includes(lookup)) throw new Error('Recheck DSH version lookup before bundling.');
        return {contents: code.replace(lookup, 'require("../package.json")'), loader: 'js'};
      });
    },
  }],
  legalComments: 'inline',
});
const packages = new Set();
for (const input of Object.keys(result.metafile.inputs)) {
  const match = input.match(/(?:^|\/)node_modules\/((?:@[^/]+\/)?[^/]+)/);
  if (match) packages.add(match[1]);
}
const licenses = path.join(dist, 'dsh-licenses');
await mkdir(licenses, {recursive: true});
const index = [];
for (const name of [...packages].sort()) {
  const dir = path.join(root, 'node_modules', name);
  const metadata = JSON.parse(await readFile(path.join(dir, 'package.json'), 'utf8'));
  const documents = (await readdir(dir)).filter(file => /^(?:licen[cs]e|copying|notice)(?:$|[.-])/i.test(file));
  if (!documents.length) throw new Error('Missing license for ' + name);
  const files = [];
  for (const file of documents) {
    const target = name.replace('/', '--') + '-' + file;
    await copyFile(path.join(dir, file), path.join(licenses, target));
    files.push(target);
  }
  index.push({name, version: metadata.version, license: metadata.license, documents: files});
}
// An incremental build can drop a dependency while its old notice is still in dist.
const currentFiles = new Set(['packages.json', ...index.flatMap(entry => entry.documents)]);
for (const entry of await readdir(licenses, {withFileTypes: true})) {
  if (entry.isFile() && !currentFiles.has(entry.name)) await unlink(path.join(licenses, entry.name));
}
await writeFile(path.join(licenses, 'packages.json'), JSON.stringify(index, null, 2) + '\n');
