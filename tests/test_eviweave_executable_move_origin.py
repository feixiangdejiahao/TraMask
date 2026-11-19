"""Real native move/copy chains and exact-version historical evidence gaps."""
import hashlib
import json
import shlex
import shutil
import subprocess

import pytest

from eviweave.blobs import BlobStore
from eviweave.source_recovery import observed_source_uses
from eviweave.trace_guest import execute
from eviweave.trajectory import Trajectory, read_trace

CONSUMER=r'''
#include <stdio.h>
int main(int argc,char **argv){
    FILE *f=fopen(argv[1],"rb");if(!f)return 10;
    char b[256];size_t n=fread(b,1,sizeof(b),f);fclose(f);
    fwrite(b,1,n,stdout);return 0;
}
'''
PROBE=r'''
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/sendfile.h>
#include <sys/stat.h>
#include <unistd.h>
int main(int argc,char **argv){
    char b;int config=open(argv[2],O_RDONLY);if(config<0)return 11;
    if(read(config,&b,1)!=1)return 12;close(config);
    if(!strcmp(argv[1],"move"))return rename(argv[3],argv[4])?13:0;
    int input=open(argv[3],O_RDONLY);if(input<0)return 14;
    struct stat st;if(fstat(input,&st))return 15;
    int output=open(argv[4],O_CREAT|O_TRUNC|O_WRONLY,0755);if(output<0)return 16;
    if(sendfile(output,input,0,st.st_size)!=st.st_size)return 17;
    close(output);close(input);return 0;
}
'''


def native_move_fixtures(out):
    external=out/'external';external.mkdir()
    cc=shutil.which('cc');assert cc is not None
    (external/'reader.c').write_text(CONSUMER)
    (external/'other.c').write_text(CONSUMER.replace('b[256]','b[128]'))
    (external/'probe.c').write_text(PROBE)
    for name in ['reader','other','probe']:
        subprocess.run([cc,'-O0','-o',str(external/name),str(external/(name+'.c'))],check=True)
    rows=[]
    for mode in ['prebuilt','rebuilt','prebuilt_chain','rebuilt_chain','directory','rebuilt_copy_move','rebuilt_move_copy']:
        directory=out/mode;directory.mkdir();repo=directory/'repo';repo.mkdir()
        (repo/'config.cfg').write_text('configuration only\n')
        (repo/'input.txt').write_text('selected validation input\n')
        (repo/'reader.c').write_text(CONSUMER)
        initial_paths=[repo/'config.cfg',repo/'input.txt',repo/'reader.c']
        if mode.startswith('prebuilt'):
            shutil.copyfile(external/'reader',repo/'prebuilt');(repo/'prebuilt').chmod(0o755)
            initial_paths.append(repo/'prebuilt')
        if mode=='directory':
            (repo/'old').mkdir()
            for name,binary in [('a','reader'),('b','other')]:
                path=repo/'old'/name;shutil.copyfile(external/binary,path);path.chmod(0o755)
                initial_paths.append(path)
        graph_dir=directory/'graph';graph_dir.mkdir();store=BlobStore(graph_dir/'blobs');store.create()
        initial=[];catalog=[];versions={}
        for path in initial_paths:
            canonical='/app/'+path.relative_to(repo).as_posix();digest=store.put(path.read_bytes())
            initial.append({'kind':'file','path':canonical,'sha256':digest})
            if path.name in {'config.cfg','input.txt','reader.c'}:
                catalog.append({'id':canonical,'path':canonical,'authored':path.name=='input.txt'})
                versions[canonical]={'path':canonical,'sha256':digest}
        graph=Trajectory(graph_dir);graph.start({'files':initial})
        def probe(kind,source,target):
            return shlex.join([str(external/'probe'),kind,'config.cfg',source,target])
        commands=[]
        if mode.startswith('rebuilt'):commands.append(shlex.join([cc,'-O0','-o','prebuilt','reader.c']))
        if mode=='directory':
            commands.extend([probe('move','old','moved'),'./moved/a input.txt','./moved/b input.txt'])
            final_paths=['/app/moved/a','/app/moved/b']
        else:
            if mode.endswith('_chain'):
                commands.extend([probe('move','prebuilt','stage'),probe('move','stage','moved')])
            elif mode=='rebuilt_copy_move':
                commands.extend([probe('copy','prebuilt','stage'),probe('move','stage','moved')])
            elif mode=='rebuilt_move_copy':
                commands.extend([probe('move','prebuilt','stage'),probe('copy','stage','moved')])
            else:commands.append(probe('move','prebuilt','moved'))
            commands.append('./moved input.txt');final_paths=['/app/moved']
        command='; '.join(commands)
        call=directory/'call';call.mkdir();(call/'command.sh').write_text(command+'\n')
        result=execute({'root':str(repo),'workdir':str(repo),'command':command,'env':{},
            'output':str(call/'output.bin'),'trace_directory':str(call/'trace'),'timeout':20},BlobStore)
        (directory/'result.json').write_text(json.dumps(result,indent=2)+'\n')
        assert result['returncode']==0 and not result['timed_out']
        result['trace']=str(call/'trace')
        graph.add_action({'id':'native','command':command,'expected':{'output':'controlled native fixture'}},result,read_trace(result))
        trajectory={'materials':graph.materials,'events':graph.events,'edges':graph.edges}
        usage=observed_source_uses(catalog,versions,trajectory,'/app')
        for name,value in [('trajectory',trajectory),('catalog',catalog),('versions',versions),('usage',usage)]:
            (directory/(name+'.json')).write_text(json.dumps(value,indent=2)+'\n')
        consumers={identity:event for identity,event in usage['executions'].items()
                   if event['executable_version']['path'] in final_paths}
        rows.append({'mode':mode,'consumers':consumers,
            'same_sha_as_prebuilt_reader':all(event['executable_version']['sha256']==hashlib.sha256((external/'reader').read_bytes()).hexdigest()
                                             for event in consumers.values())})
    (out/'summary.json').write_text(json.dumps(rows,indent=2)+'\n')
    return out


@pytest.fixture(scope='module')
def native_move_data(tmp_path_factory):
    return native_move_fixtures(tmp_path_factory.mktemp('executable_moves'))


def test_real_prebuilt_rename_and_chain_preserve_unknown(native_move_data):
    for row in json.loads((native_move_data/'summary.json').read_text()):
        if row['mode'] not in {'prebuilt','prebuilt_chain','directory'}:continue
        for event in row['consumers'].values():
            assert not event['repository_linked'] and event['executable_producer'] is None
            assert event['producer_repository_sources']==[]
            assert event['unresolved_executable_content_origin']['reason']=='source_content_producer_not_observed'
            assert len(event['executable_content_transfers'])==(2 if row['mode']=='prebuilt_chain' else 1)


def test_real_rebuild_move_and_mixed_chains_keep_write_source(native_move_data):
    for row in json.loads((native_move_data/'summary.json').read_text()):
        if not row['mode'].startswith('rebuilt'):continue
        assert row['same_sha_as_prebuilt_reader']
        graph=json.loads((native_move_data/row['mode']/'trajectory.json').read_text())
        for event in row['consumers'].values():
            assert event['repository_linked'] and event['producer_repository_sources']==['/app/reader.c']
            assert graph['events'][event['executable_producer']]['kind']=='write'
            kinds=[transfer['kind'] for transfer in event['executable_content_transfers']]
            expected={'rebuilt':['rename'],'rebuilt_chain':['rename','rename'],
                      'rebuilt_copy_move':['rename','file_copy'],'rebuilt_move_copy':['file_copy','rename']}
            assert kinds==expected[row['mode']]
            assert 'unresolved_executable_content_origin' not in event


def test_real_directory_rename_binds_each_exact_source(native_move_data):
    row=next(row for row in json.loads((native_move_data/'summary.json').read_text()) if row['mode']=='directory')
    assert len(row['consumers'])==2
    graph=json.loads((native_move_data/'directory/trajectory.json').read_text())
    sha=set();events=set()
    for event in row['consumers'].values():
        transfer,=event['executable_content_transfers']
        source=graph['materials'][transfer['source_material']]
        target=graph['materials'][transfer['target_material']]
        assert source['path']==target['path'].replace('/app/moved/','/app/old/')
        assert source['sha256']==target['sha256']
        sha.add(target['sha256']);events.add(transfer['event'])
    assert len(sha)==2 and len(events)==1


@pytest.mark.parametrize('gap,reason',[
    ('missing_edge','rename_source_version_not_recorded'),
    ('different_version','rename_source_content_mismatch')])
def test_historical_move_source_gap_retains_explicit_unknown(native_move_data,gap,reason):
    directory=native_move_data/'rebuilt'
    graph=json.loads((directory/'trajectory.json').read_text())
    original=json.loads((directory/'usage.json').read_text())
    identity,event=next((identity,event) for identity,event in original['executions'].items()
                        if event['executable_version']['path']=='/app/moved')
    transfer,=event['executable_content_transfers']
    if gap=='missing_edge':
        graph['edges']=[edge for edge in graph['edges'] if edge!=[transfer['source_material'],transfer['event'],'moves_bytes']]
    else:graph['materials'][transfer['source_material']]['sha256']='0'*64
    usage=observed_source_uses(json.loads((directory/'catalog.json').read_text()),
        json.loads((directory/'versions.json').read_text()),graph,'/app')
    result=usage['executions'][identity]
    assert result['executable_producer'] is None and not result['repository_linked']
    assert result['unresolved_executable_content_origin']['reason']==reason
    assert usage['sources']==original['sources'] and result['input_bindings']==event['input_bindings']
