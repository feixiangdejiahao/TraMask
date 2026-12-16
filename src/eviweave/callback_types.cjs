// Resolve declarations in the delivered workspace. Restrict diagnostics to
// the proposed clients, even if a directly imported library is large.
const fs = require('node:fs')
const path = require('node:path')
const clients = JSON.parse(fs.readFileSync(0, 'utf8'))
let compiler
try {
  compiler = require.resolve(process.argv[2])
} catch (error) {
  if (error.code !== 'MODULE_NOT_FOUND') throw error
  console.log(JSON.stringify(clients.map(() => ({status:'unknown', reason:'missing_compiler'}))))
  process.exit(0)
}
const ts = require(compiler)
const config = ['tsconfig.base.json', 'tsconfig.json'].find(p => fs.existsSync(p))
const options = {strict:true, target:ts.ScriptTarget.ES2022, module:ts.ModuleKind.NodeNext}
if (config) {
  const read = ts.readConfigFile(config, ts.sys.readFile)
  if (read.error) throw Error(ts.flattenDiagnosticMessageText(read.error.messageText,' '))
  const settings = ts.convertCompilerOptionsFromJson(read.config.compilerOptions || {}, process.cwd())
  if (settings.errors.length) throw Error(JSON.stringify(settings.errors))
  Object.assign(options, settings.options)
}
const program = ts.createProgram(clients.flatMap(c => c.files), {
  ...options, noEmit:true, incremental:false, composite:false, types:[],
  moduleDetection:ts.ModuleDetectionKind.Force
})
const checker = program.getTypeChecker()
const clean = s => s.replaceAll(process.cwd()+'/', '')
function analyze(file, position) {
  const src = program.getSourceFile(file)
  const errors = program.getSyntacticDiagnostics(src)
  if (errors.length) return {syntax:errors.map(d => d.code)}
  const diagnostics = program.getSemanticDiagnostics(src)
  const callbacks = []
  for (let n=ts.getTokenAtPosition(src,position); n; n=n.parent) {
    if (!ts.isArrowFunction(n) && !ts.isFunctionExpression(n)) continue
    const call = n.parent
    if (!ts.isCallExpression(call)) continue
    const i = call.arguments.indexOf(n)
    const param = checker.getResolvedSignature(call)?.declaration?.parameters[i]
    const context = checker.getContextualType(n)
    const entry = {call:call.expression.getText(), argument:i, assignable:null}
    callbacks.push(entry)
    if (!context || !param) continue
    const f = param.getSourceFile()
    const decl = f === src ? '<client>' : path.relative(process.cwd(), f.fileName)
    entry.parameter = decl + ':' + param.getStart(f)
    const actual = checker.getTypeAtLocation(n).getCallSignatures()
    const required = context.getCallSignatures()
    if (actual.length !== 1 || required.length !== 1) continue
    const a = actual[0].getReturnType(), b = required[0].getReturnType()
    if ((a.flags|b.flags) & (ts.TypeFlags.Any|ts.TypeFlags.Unknown|ts.TypeFlags.TypeParameter)) continue
    entry.supplied = clean(checker.typeToString(a,n))
    entry.required = clean(checker.typeToString(b,n))
    entry.assignable = checker.isTypeAssignableTo(a,b)
    entry.errors = diagnostics.filter(d => d.start >= n.getStart() && d.start < n.end)
      .map(d => ({code:d.code, line:src.getLineAndCharacterOfPosition(d.start).line+1,
                  message:clean(ts.flattenDiagnosticMessageText(d.messageText,' '))}))
  }
  return {callbacks}
}

function check(client) {
  const [control, variant] = client.files.map(f => analyze(f, client.position))
  const result = {compiler:ts.version, control, variant, status:'unknown', reason:'unresolved_registration'}
  const a=control.callbacks, b=variant.callbacks
  if (!a || !b) return {...result, reason:'syntax_error'}
  if (!a.length || a.length!==b.length) return result
  const same = (x,y) => x.parameter && x.parameter===y.parameter &&
    x.call===y.call && x.argument===y.argument
  for (const [i,x] of a.entries()) {
    const y=b[i]
    if (same(x,y) && x.assignable===true && y.assignable===false &&
        !x.errors.length && y.errors.length) {
      return {...result, status:'conflict', reason:'new_callback_type_error'}
    }
  }
  if (a.every((x,i) => same(x,b[i]) && x.assignable && b[i].assignable &&
      !x.errors.length && !b[i].errors.length)) {
    return {...result, status:'compatible', reason:'local_callback_types'}
  }
  return result
}
console.log(JSON.stringify(clients.map(check)))
