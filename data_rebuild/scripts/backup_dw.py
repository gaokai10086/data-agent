#!/usr/bin/env python3
"""Create a logical backup. This script does not delete or alter dw."""
import argparse,hashlib,os,shutil,subprocess
from pathlib import Path

def env(path):
 vals={}
 for line in Path(path).read_text().splitlines():
  if '=' in line and not line.lstrip().startswith('#'):
   k,v=line.split('=',1); vals[k]=v.strip().strip('"').strip("'")
 return vals
ap=argparse.ArgumentParser(); ap.add_argument('--output',required=True); ap.add_argument('--env-file',default='.env'); a=ap.parse_args(); cfg=env(a.env_file)
if not shutil.which('mysqldump'): raise SystemExit('mysqldump 不在 PATH 中，请安装客户端后重试')
out=Path(a.output); out.parent.mkdir(parents=True,exist_ok=True); password=cfg.get('DB_DW_PASSWORD','')
cmd=['mysqldump','--single-transaction','--routines','--triggers','--hex-blob','--set-gtid-purged=OFF','-h',cfg.get('DB_DW_HOST','localhost'),'-P',cfg.get('DB_DW_PORT','3306'),'-u',cfg['DB_DW_USER'],'dw']
with out.open('wb') as f:
 p=subprocess.run(cmd,env={**os.environ,'MYSQL_PWD':password},stdout=f,stderr=subprocess.PIPE)
if p.returncode: out.unlink(missing_ok=True); raise SystemExit(p.stderr.decode(errors='replace'))
digest=hashlib.sha256(out.read_bytes()).hexdigest(); (out.with_suffix(out.suffix+'.sha256')).write_text(digest+'  '+out.name+'\n'); print(f'backup={out}\nsha256={digest}\nbytes={out.stat().st_size}')
