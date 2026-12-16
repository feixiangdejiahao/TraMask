p='db.go'
lines=open(p).read().split('\n')
out=[]
i=0
while i < len(lines):
    l=lines[i]
    if l.strip().startswith('func (d *DB) commitWrite('):
        out.append(l)
        i+=1
        # append the rest of the signature line
        while '(*memTable, error) {' not in l:
            out.append(lines[i]); l=lines[i]; i+=1
        # find the line 'repr := b.Repr()'
        while lines[i].strip()!='repr := b.Repr()':
            out.append(lines[i]); i+=1
        out.append(lines[i]); i+=1  # repr line
        block=[
            '',
            '\tvar syncOpts wal.SyncOptions',
            '\tif syncWG != nil {',
            '\t\t// This is a Sync commit: prepare the durability tracking state and',
            '\t\t// arrange for the durability tracker to be notified when the WAL sync',
            '\t\t// completes.',
            '\t\tif !b.syncPrepared {',
            '\t\t\tb.syncPrepared = true',
            '\t\t\tb.syncCommit = true',
            '\t\t\tb.durableJobID = d.durabilityTracker.nextJobID()',
            '\t\t\tb.batchSize = len(repr)',
            '\t\t\tb.keyCount = b.Count()',
            '\t\t\tb.syncStart = crtime.NowMono()',
            '\t\t}',
            '\t\tsyncOpts = wal.SyncOptions{',
            '\t\t\tDone:           syncWG,',
            '\t\t\tErr:            syncErr,',
            '\t\t\tOnSyncComplete: d.batchSyncCompleteCallback(b),',
            '\t\t}',
            '\t}',
            '',
        ]
        out.extend(block)
        continue
    # Replace WriteRecord SyncOptions literals
    if 'WriteRecord(repr, wal.SyncOptions{Done: syncWG, Err: syncErr}, b)' in l:
        indent=l[:len(l)-len(l.lstrip())]
        out.append(indent+'size, err = d.mu.log.writer.WriteRecord(repr, syncOpts, b)')
        i+=1
        continue
    out.append(l)
    i+=1

s='\n'.join(out)

# Add helper before iterAlloc
old='''type iterAlloc struct {
'''
new='''// batchSyncCompleteCallback returns a callback that is invoked by the WAL
// writer when the WAL sync for a Sync commit completes, whether successfully or
// with an error. The callback is invoked before the commit's WaitGroup is
// signaled, so the batch has not yet been released by the committing goroutine.
func (d *DB) batchSyncCompleteCallback(b *Batch) func() {
	return func() {
		d.durabilityTracker.onBatchSyncComplete(b)
	}
}

type iterAlloc struct {
'''
assert old in s, "helper anchor"
s=s.replace(old,new,1)
open(p,'w').write(s)
print('done')
