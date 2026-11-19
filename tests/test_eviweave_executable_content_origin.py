"""Small native programs, traced locally; no historical SUT or replay."""
import hashlib
import json
from pathlib import Path
import shlex
import shutil
import subprocess

from eviweave.blobs import BlobStore
from eviweave.trace_guest import execute
from eviweave.trajectory import Trajectory, read_trace
from eviweave.source_recovery import observed_source_uses

import pytest

CONSUMER = r'''
#include <stdio.h>
int main(int argc,char **argv){
    FILE *f=fopen(argv[1],"rb"); if(!f)return 10;
    char b[256];size_t n=fread(b,1,sizeof(b),f);fclose(f);
    fwrite(b,1,n,stdout);return 0;
}
'''

PROBE = r'''
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/sendfile.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>
int main(int argc,char **argv){
    char b;int config=open(argv[2],O_RDONLY);if(config<0)return 11;
    if(read(config,&b,1)!=1)return 12;close(config);
    int input=open(argv[3],O_RDONLY);if(input<0)return 13;
    printf("open_access_mode=%d\n",fcntl(input,F_GETFL)&O_ACCMODE);
    if(!strcmp(argv[1],"observe")){
        if(read(input,&b,1)!=1)return 14;
    }else{
        struct stat st;if(fstat(input,&st))return 15;
        int partial=!strcmp(argv[1],"partial");
        int noop=!strcmp(argv[1],"noop_sendfile")||!strcmp(argv[1],"noop_cfr");
        int output=open(argv[4],partial||noop?O_WRONLY:O_CREAT|O_TRUNC|O_WRONLY,0755);if(output<0)return 16;
        off_t count=partial?1:st.st_size;
        if(noop&&lseek(input,st.st_size,SEEK_SET)!=st.st_size)return 17;
        ssize_t copied=!strcmp(argv[1],"noop_cfr")
            ?syscall(SYS_copy_file_range,input,0,output,0,1,0)
            :sendfile(output,input,0,noop?1:count);
        if(copied!=(noop?0:count))return 18;
        close(output);
    }
    close(input);return 0;
}
'''


def native_fixtures(out):
    external=out/'external';external.mkdir()
    cc=shutil.which('cc')
    assert cc is not None
    (external/'consumer.c').write_text(CONSUMER)
    (external/'probe.c').write_text(PROBE)
    subprocess.run([cc,'-O0','-o',str(external/'reader'),str(external/'consumer.c')],check=True)
    subprocess.run([cc,'-O0','-o',str(external/'probe'),str(external/'probe.c')],check=True)
    changed=observed_source_uses
    results=[]
    for mode in ['observe','copy','partial','rebuild','rebuild_copy','rebuild_noop_sendfile','rebuild_noop_cfr']:
        target=out/mode;target.mkdir();repo=target/'repo';repo.mkdir()
        (repo/'config.cfg').write_text('configuration only\n')
        (repo/'input.txt').write_text('selected validation input\n')
        (repo/'consumer.c').write_text(CONSUMER)
        (repo/'alias').symlink_to(external/'reader')
        graph_dir=target/'graph';graph_dir.mkdir();store=BlobStore(graph_dir/'blobs');store.create()
        initial=[];catalog=[];versions={}
        initial_paths=[repo/'config.cfg',repo/'input.txt',repo/'consumer.c',external/'reader']
        if mode=='partial':
            shutil.copyfile(external/'reader',repo/'copied');(repo/'copied').chmod(0o755)
            initial_paths.append(repo/'copied')
        for path in initial_paths:
            raw=path.read_bytes();digest=store.put(raw)
            canonical='/app/'+path.name if path.parent==repo else str(path)
            initial.append({'kind':'file','path':canonical,'sha256':digest})
            if path.parent==repo and path.name!='copied':
                sid=canonical;catalog.append({'id':sid,'path':canonical,'authored':path.name=='input.txt'})
                versions[sid]={'path':canonical,'sha256':digest}
        graph=Trajectory(graph_dir);graph.start({'files':initial})
        if mode=='observe':
            command=shlex.join([str(external/'probe'),'observe','config.cfg','alias'])+'; ./alias input.txt'
            expected_path=str(external/'reader')
        elif mode in {'copy','partial'}:
            command=shlex.join([str(external/'probe'),mode,'config.cfg','alias','copied'])+'; ./copied input.txt'
            expected_path='/app/copied'
        else:
            command=shlex.join([cc,'-O0','-o','rebuilt','consumer.c'])+'; ./rebuilt input.txt'
            expected_path='/app/rebuilt'
            if mode in {'rebuild_copy','rebuild_noop_sendfile','rebuild_noop_cfr'}:
                noop=mode.startswith('rebuild_noop')
                probe_mode=('noop_sendfile' if mode=='rebuild_noop_sendfile' else 'noop_cfr') if noop else 'copy'
                destination='rebuilt' if noop else 'copied'
                command=shlex.join([cc,'-O0','-o','rebuilt','consumer.c'])+'; '+shlex.join([str(external/'probe'),probe_mode,'config.cfg','alias' if noop else 'rebuilt',destination])+'; ./'+destination+' input.txt'
                expected_path='/app/'+destination
        call=target/'call';call.mkdir();(call/'command.sh').write_text(command+'\n')
        result=execute({'root':str(repo),'workdir':str(repo),'command':command,'env':{},
                        'output':str(call/'output.bin'),'trace_directory':str(call/'trace'),'timeout':20},BlobStore)
        assert result['returncode']==0 and not result['timed_out']
        result['trace']=str(call/'trace')
        graph.add_action({'id':'native','command':command,'expected':{'output':'controlled native fixture'}},result,read_trace(result))
        trajectory={'materials':graph.materials,'events':graph.events,'edges':graph.edges}
        (target/'catalog.json').write_text(json.dumps(catalog)+'\n')
        (target/'versions.json').write_text(json.dumps(versions)+'\n')
        (target/'trajectory.json').write_text(json.dumps(trajectory,indent=2)+'\n')
        usages={name:implementation(catalog,versions,trajectory,'/app')
                for name,implementation in [('changed',changed)]}
        for name,usage in usages.items():
            (target/(name+'_usage.json')).write_text(json.dumps(usage,indent=2)+'\n')
        execution_id=next(i for i,e in usages['changed']['executions'].items()
                          if e['executable_version']['path']==expected_path)
        records={name:usage['executions'][execution_id] for name,usage in usages.items()}
        producer=records['changed']['executable_producer']
        row={'mode':mode,'execution':execution_id,'changed':records['changed'],
             'content_producer_kind':None if producer is None else graph.events[producer]['kind'],
             'same_bytes_as_external_reader':records['changed']['executable_version']['sha256']==hashlib.sha256((external/'reader').read_bytes()).hexdigest(),
             'stdout':(call/'output.bin').read_text(),
             'exact_copy_edges':[e for e in graph.edges if e[2]=='copies_bytes']}
        if mode=='observe':
            assert not records['changed']['repository_linked']
            assert records['changed']['unresolved_executable_content_origin']
            assert row['same_bytes_as_external_reader']
        elif mode in {'copy','partial'}:
            assert not records['changed']['repository_linked'] and row['exact_copy_edges']
            assert row['same_bytes_as_external_reader']
            if mode=='copy':
                assert records['changed']['executable_content_transfers']
            else:
                assert records['changed']['unresolved_executable_content_origin']['reason']=='partial_or_nonidentity_file_copy'
        else:
            assert records['changed']['repository_linked']
            assert '/app/consumer.c' in records['changed']['producer_repository_sources']
            assert row['content_producer_kind']=='write'
            if mode=='rebuild_copy':
                assert records['changed']['executable_content_transfers']
                assert records['changed']['producer_repository_sources']==['/app/consumer.c']
            if mode.startswith('rebuild_noop'):
                copy_events=[event for event in graph.events.values() if event['kind']=='file_copy']
                assert len(copy_events)==1 and copy_events[0]['bytes']==0
                assert records['changed']['producer_repository_sources']==['/app/consumer.c']
                assert 'unresolved_executable_content_origin' not in records['changed']
        results.append(row)
    (out/'summary.json').write_text(json.dumps({'fixtures':results,'scope':'Controlled native fixtures only; no SUT/replay. Full copy inherits content provenance; partial copy remains unknown; rebuild with identical SHA remains repository-linked.'},indent=2)+'\n')

    return out


@pytest.fixture
def native_data(tmp_path):
    return native_fixtures(tmp_path)


def test_real_native_readonly_copy_partial_and_rebuild_ownership(native_data):
    records=json.loads((native_data/'summary.json').read_text())['fixtures']
    assert [r['mode'] for r in records]==['observe','copy','partial','rebuild','rebuild_copy','rebuild_noop_sendfile','rebuild_noop_cfr']
    assert all(r['same_bytes_as_external_reader'] for r in records)


def test_historical_copy_without_captured_ranges_stays_unknown(native_data):
    target=native_data/'copy'
    graph=json.loads((target/'trajectory.json').read_text())
    for event in graph['events'].values():
        if event['kind']=='file_copy':
            for field in ['source_size','source_range','target_range','bytes']:
                event.pop(field)
    usage=observed_source_uses(json.loads((target/'catalog.json').read_text()),
        json.loads((target/'versions.json').read_text()),graph,'/app')
    original=json.loads((target/'changed_usage.json').read_text())
    assert usage['sources']==original['sources']
    execution_id=json.loads((native_data/'summary.json').read_text())['fixtures'][1]['execution']
    consumer=usage['executions'][execution_id]
    assert not consumer['repository_linked']
    origin=consumer['unresolved_executable_content_origin']
    assert origin['reason']=='file_copy_ranges_not_recorded'
    assert origin['source_material'] and origin['target_material']
    assert origin['source_range'] is None and origin['target_range'] is None
