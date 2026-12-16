/* Bind historical JavaScript callers against submitted project declarations.
 * Read source data from stdin and return source coordinates on stdout. */
'use strict';

const fs = require('node:fs');
const crypto = require('node:crypto');
const compiler = process.argv[2];
const ts = require(compiler || 'typescript');
if (ts.version !== '6.0.3') throw Error('Expected TypeScript 6.0.3, got ' + ts.version);
const digest = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const {sources, submitted, inventory} = JSON.parse(fs.readFileSync(0, 'utf8'));
const fileRows = new Map();
for (const [id, s] of Object.entries(sources)) {
  if (submitted[s.path] === s.sha256 && /\.[cm]?[jt]sx?$/.test(s.path)) {
    fileRows.set(s.path, {...s, source: id});
  }
}
const options = {allowJs: true, checkJs: true, noLib: true, noEmit: true,
  target: ts.ScriptTarget.ESNext, module: ts.ModuleKind.NodeNext,
  moduleResolution: ts.ModuleResolutionKind.NodeNext};
function checkerFor(files, root) {
  const host = {
    fileExists: k => files.has(k), readFile: k => files.get(k)?.text,
    getSourceFile: (k, ver) => files.has(k) ? ts.createSourceFile(k, files.get(k).text, ver, true) : undefined,
    writeFile() { throw Error('unexpected emit'); },
    getDefaultLibFileName: () => 'lib.d.ts', getCurrentDirectory: () => '/',
    getDirectories: () => [], getCanonicalFileName: k => k, useCaseSensitiveFileNames: () => true,
    getNewLine: () => '\n'
  };
  const program = ts.createProgram({rootNames: [root], options, host});
  return {program, checker: program.getTypeChecker()};
}
function visit(node, fn) {
  if (fn(node) !== false) ts.forEachChild(node, child => { visit(child, fn); });
}
const loc = n => [n.getSourceFile().fileName, n.getStart(), n.end];
function concrete(checker, node) {
  let sym = checker.getSymbolAtLocation(node);
  if (sym && sym.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym);
  return sym?.valueDeclaration;
}
function range(n) {
  const file = n.getSourceFile();
  return [Buffer.byteLength(file.text.slice(0, n.getStart(file))), Buffer.byteLength(file.text.slice(0, n.end))];
}
function directLocalReceiver(checker, expression) {
  if (!ts.isIdentifier(expression)) return;
  // Resolve the implementation across imports, but group callers by their
  // own lexical binding. Two aliases can point to the same exported object.
  const local = checker.getSymbolAtLocation(expression);
  const decl = concrete(checker, expression);
  if (!decl || !ts.isVariableDeclaration(decl) || !ts.isVariableDeclarationList(decl.parent) ||
      !(decl.parent.flags & ts.NodeFlags.Const) || !decl.initializer ||
      !ts.isNewExpression(decl.initializer) || !ts.isIdentifier(decl.initializer.expression)) return;
  const cls = concrete(checker, decl.initializer.expression);
  if (cls && ts.isClassDeclaration(cls)) return {local, cls};
}
function rootsOfConsumer(checker, file, p, issues) {
  const groups = new Map();
  const [from, to] = p.body_range;
  function inspect(n) {
    const [a,b] = range(n);
    if (b <= from || a >= to) return false;
    if (a < from || b > to || !ts.isCallExpression(n) || !ts.isPropertyAccessExpression(n.expression)) return;
    const hit = directLocalReceiver(checker, n.expression.expression);
    if (!hit) return;
    const method = concrete(checker, n.expression.name);
    if (!method || !ts.isMethodDeclaration(method) || method.parent !== hit.cls) {
      issues.add('unresolved_or_other_owner_method'); return;
    }
    if (fileRows.get(hit.cls.getSourceFile().fileName)?.text !== hit.cls.getSourceFile().text) {
      issues.add('receiver_class_outside_submitted_snapshot'); return;
    }
    const binding = hit.local.declarations.find(d => d.getSourceFile() === file);
    if (!binding || !binding.name || !ts.isIdentifier(binding.name)) {
      issues.add('no_local_receiver_binding'); return;
    }
    if (!groups.has(hit.local)) groups.set(hit.local, {binding:binding.name, cls:hit.cls, calls:[], methods:new Set()});
    const group = groups.get(hit.local);
    group.methods.add(method);
    group.calls.push({range: range(n), method: n.expression.name.text});
  }
  visit(file, inspect);
  return [...groups.values()];
}
function declarationClosure(checker, group) {
  const pieces = new Map(), seen = new Set(), edges = new Map(), issues = new Set();
  const queue = [];
  function enqueue(node, from, reason) {
    const file = node.getSourceFile();
    if (fileRows.get(file.fileName)?.text !== file.text) return;
    if (file.parseDiagnostics.length) {
      issues.add('submitted_module_parse_error: ' + file.fileName);
      return;
    }
    const key = JSON.stringify(loc(node));
    if (from) {
      const edge = {from: loc(from), to: loc(node), reason};
      edges.set(JSON.stringify(edge), edge);
    }
    if (seen.has(key)) return;
    seen.add(key);
    queue.push(node);
  }
  const cls = group.cls;
  enqueue(cls);
  for (const n of cls.members) if (ts.isConstructorDeclaration(n)) enqueue(n, cls, 'observed_construction');
  for (const n of group.methods) enqueue(n);
  while (queue.length) {
    const root = queue.pop(), sf = root.getSourceFile();
    const s = fileRows.get(sf.fileName), raw = Buffer.from(s.text);
    const [start,end] = range(root);
    const name = root.name ? root.name.getText(sf) : ts.SyntaxKind[root.kind];
    const spans = ts.isClassDeclaration(root)
      ? [[start, Buffer.byteLength(sf.text.slice(0, root.members.pos))],
         [Buffer.byteLength(sf.text.slice(0, root.members.end)), end]]
      : [[start,end]];
    const key = JSON.stringify(loc(root));
    pieces.set(key, {source:s.source, path:s.path, sha256:s.sha256, name, kind:ts.SyntaxKind[root.kind],
      ranges:spans, text:spans.map(([a,b]) => raw.subarray(a,b).toString()).join('\n')});
    if (ts.isClassDeclaration(root)) continue;
    visit(root, n => {
      if (ts.isTypeNode(n)) return false;
      if (ts.isNewExpression(n)) {
        const c = concrete(checker,n.expression);
        if (c && ts.isClassDeclaration(c)) {
          enqueue(c,root,'constructed_class');
          for (const m of c.members) if (ts.isConstructorDeclaration(m)) enqueue(m,root,'constructor');
        }
      }
      if (!ts.isIdentifier(n)) return;
      const sym = checker.getSymbolAtLocation(n);
      if (sym && (sym.flags & ts.SymbolFlags.Alias) && !checker.getAliasedSymbol(sym)?.valueDeclaration) {
        const importNode = sym.declarations?.[0];
        let stmt = importNode;
        while (stmt && !ts.isImportDeclaration(stmt)) stmt = stmt.parent;
        if (stmt) issues.add('no_runtime_declaration_for_import: ' + stmt.moduleSpecifier.text + ' / ' + n.text);
      }
      const d = concrete(checker,n);
      if (!d || d === root) return;
      if (d.getSourceFile()===sf && root.pos <= d.pos && d.end <= root.end) return;
      if (ts.isClassDeclaration(d) || ts.isMethodDeclaration(d) || ts.isPropertyDeclaration(d) ||
          ts.isFunctionDeclaration(d) || (ts.isVariableDeclaration(d) &&
          ts.isSourceFile(d.parent?.parent?.parent))) {
        enqueue(d,root,'bound_runtime_identifier');
      }
    });
  }
  return {pieces:[...pieces.values()].sort((a,b)=>a.path.localeCompare(b.path)||a.ranges[0][0]-b.ranges[0][0]),
    edges_utf16:[...edges.values()],issues:[...issues]};
}
const bySource = new Map();
for (const program of inventory) {
  if (!bySource.has(program.source)) bySource.set(program.source, []);
  bySource.get(program.source).push(program);
}
const materials = new Map(), links = [], controls = [];
for (const [source, rows] of bySource) {
  const p = sources[source];
  const files = new Map(fileRows);
  files.set(p.path, {...p, source});
  const {program,checker} = checkerFor(files, p.path);
  const file=program.getSourceFile(p.path);
  if (file.parseDiagnostics.length) {
    controls.push(...rows.map(r=>({A:r.id,issues:file.parseDiagnostics.map(d=>({code:d.code,start:d.start}))})));
    continue;
  }
  for (const r of rows) {
    const issues = new Set();
    const groups=rootsOfConsumer(checker,file,r,issues);
    if (!groups.length) controls.push({A:r.id,issues:[...issues]});
    for (const group of groups) {
      const b=declarationClosure(checker,group);
      const identity=b.pieces.map(({source,ranges})=>[source,ranges]);
      const id=digest(JSON.stringify(identity));
      if (!materials.has(id)) materials.set(id, {id, kind:'observed_receiver_declarations',
        agent_eligible:false, ...b});
      links.push({A:r.id,B:id,source:r.source,range:r.body_range,local:group.binding.getText(file),
        local_binding:range(group.binding),owner:group.cls.name?.text,owner_source:fileRows.get(group.cls.getSourceFile().fileName).source,
        calls:group.calls,receiver_method_roots:[...group.methods].map(m=>({name:m.name.getText(),
          source:fileRows.get(m.getSourceFile().fileName).source,range:range(m)}))});
    }
  }
}
process.stdout.write(JSON.stringify({materials: [...materials.values()], links, unresolved: controls}));
