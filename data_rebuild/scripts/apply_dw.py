#!/usr/bin/env python3
"""Load an isolated target database. Production dw writes need two explicit flags."""
from __future__ import annotations
import argparse,csv,os,subprocess
from pathlib import Path
import pymysql

def env(path):
 vals={}
 for line in Path(path).read_text().splitlines():
  if '=' in line and not line.lstrip().startswith('#'):
   k,v=line.split('=',1); vals[k]=v.strip().strip('"').strip("'")
 return vals
ap=argparse.ArgumentParser(); ap.add_argument('--database',default='dw_test'); ap.add_argument('--dataset',required=True); ap.add_argument('--env-file',default='.env'); ap.add_argument('--confirm-dw-write',action='store_true'); ap.add_argument('--skip-backup',action='store_true'); a=ap.parse_args()
if a.database=='dw' and not a.confirm_dw_write: raise SystemExit('为保护原 dw，必须显式传入 --confirm-dw-write。当前未执行任何写操作。')
if a.database=='dw' and not a.skip_backup:
 backup=Path(a.dataset).parent/'dw_backup_before_apply.sql'; subprocess.run(['python3',str(Path(__file__).with_name('backup_dw.py')),'--output',str(backup),'--env-file',a.env_file],check=True)
cfg=env(a.env_file); conn=pymysql.connect(host=cfg.get('DB_DW_HOST','localhost'),port=int(cfg.get('DB_DW_PORT','3306')),user=cfg['DB_DW_USER'],password=cfg['DB_DW_PASSWORD'],autocommit=False,local_infile=False)
try:
 with conn.cursor() as cur:
  cur.execute(f"CREATE DATABASE IF NOT EXISTS `{a.database}` CHARACTER SET utf8mb4")
 conn.select_db(a.database)
 schema=Path(__file__).parents[1]/'sql/schema.sql'; statements=[x.strip() for x in schema.read_text().split(';') if x.strip()]
 with conn.cursor() as cur:
  for sql in statements: cur.execute(sql)
  tables=['dim_user','dim_product','dim_store','dim_promotion','fact_order','fact_order_detail']
  for table in tables:
   with (Path(a.dataset)/f'{table}.csv').open(encoding='utf-8',newline='') as f:
    rows=csv.DictReader(f); cols=rows.fieldnames; sql=f"INSERT INTO `{table}` ({','.join('`'+c+'`' for c in cols)}) VALUES ({','.join(['%s']*len(cols))})"
    batch=[]
    for row in rows:
     batch.append(tuple(None if v=='' else v for v in row.values()))
     if len(batch)>=1000: cur.executemany(sql,batch); batch=[]
    if batch: cur.executemany(sql,batch)
 conn.commit(); print(f'loaded {a.database} from {a.dataset}')
except Exception:
 conn.rollback(); raise
finally: conn.close()
