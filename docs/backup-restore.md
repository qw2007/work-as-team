# 备份与恢复（运维手册）

> 这份文件讲**现在到底备份了什么、备到哪、怎么验、怎么恢复**，以及两条踩过的坑。
> 演练步骤与判定标准见 [backup-drill.md](backup-drill.md)。

## 1. 三层备份

| 层 | 由谁做 | 落在哪 | 频率 | 保留 |
| --- | --- | --- | --- | --- |
| 数据库 + 配置 | `scripts/backup.sh`（`wat-backup.service`，每天 03:15） | `/root/backups/wat-YYYYMMDD-HHMMSS.dump`、`config-*.tgz` | 每天一次 | 本地 30 天 |
| 小时快照 | `scripts/backup-hourly.sh`（`wat-backup-hourly.timer`） | `/root/backups/hourly-YYYYMMDD-HH.dump` | 每小时 | 本地 48 份（`KEEP_HOURLY=48`） |
| 异地 | `scripts/offsite-backup.sh`（同一个 unit 的第二个 `ExecStart`） | `oss://wat-backup-<你的bucket>/wat/` | 每天一次（跟着 backup.sh 跑） | 远端 30 天 |

两个 unit 的关系：

```ini
# /etc/systemd/system/wat-backup.service
ExecStart=/usr/bin/env bash /root/work-as-team/scripts/backup.sh
ExecStart=-/usr/bin/env bash /root/work-as-team/scripts/offsite-backup.sh
EnvironmentFile=-/etc/wat-backup.env
```

`ExecStart` 前面的 `-` 表示「这一步失败不算整个 unit 失败」——**它同时也是这套东西最容易骗人的地方**，见 §4。

## 2. 异地怎么配（一次就好）

```bash
# 1) /etc/wat-backup.env
BUCKET=wat-backup-<你的bucket>
KEEP_DAYS=30

# 2) /root/.ossutilconfig（OSS AK，只落在服务器上，不进仓库）
[Credentials]
language=CH
endpoint=oss-cn-hangzhou.aliyuncs.com
accessKeyID=LTAI...
accessKeySecret=...

# 3) 手动验一次
bash /root/work-as-team/scripts/offsite-backup.sh
```

判定标准：

```bash
[offsite] uploaded 2026-11-24T21:52:01+08:00
[offsite] ok 2026-11-24T21:52:01+08:00 (keep 30d)
cat /root/backups/.offsite.json
# {"state":"ok","detail":"已上传到 oss://wat-backup-<你的bucket>/wat/（本机 76 个文件，远端留 30 天）","ok":true}
```

`/health` 的 `offsite` 组件读的就是这个 `.offsite.json`：状态戳只有三种值——`ok` / `unconfigured` / `failed`，面板上看到 `degraded` 里带 `offsite`，先去读这个文件，不要先怀疑网络。

## 3. hourly 只推每天第一份

`hourly-*.dump` 每小时一份，30 天 × 24 ≈ 720 个对象，把桶撑得很不好看，而这批快照的价值只在「当天最早那一份」。所以 `offsite-backup.sh` 分两步：

```bash
# 整目录上传时排除 hourly
ossutil cp -r "$SRC/" "oss://$BUCKET/$PREFIX" --update -f --exclude "hourly-*"

# 再单独推「本机当天最早一份」
for day in $(ls -1 "$SRC" | grep -oE '^hourly-[0-9]{8}' | cut -d- -f2 | sort -u); do
  first="$(ls -1 "$SRC"/hourly-"$day"-*.dump | sort | head -1)"
  ossutil cp -f "$first" "oss://$BUCKET/$PREFIX"
done
```

**清理远端多余 hourly 时，keep 判据必须用本机的文件名。** 第一版按「远端列表里每天最小 HH」算，结果刚上传的那份被自己删掉了：

```
[offsite] hourly first-of-day: hourly-20261120-11.dump
[offsite] removed extra hourly: …/hourly-20261120-11.dump     ← 同一份
```

原因：远端还留着更早小时的陈旧对象（`hourly-20261120-08`），远端最小值是 08 而不是 11。改成先把本机 keep 名单写进临时文件、再按名单删远端之后：

```
run1 → 删掉历史多余的，保留 5 个（每天一份）
run2 → 零删除（幂等）
远端 hourly 124 → 5，总对象 245 → 126
```

## 4. 坑一：`systemctl status` 是绿的，但异地备份从来没发生过

2026-11-24 之前 `/etc/wat-backup.env` 里 `BUCKET=` 是空的，`offsite-backup.sh:31` 一直走「跳过：没配 BUCKET（本地备份照常）」那条分支；又因为 `ExecStart=-`，unit 永远 `active (exited)`。

**判断顺序**：不要看 `systemctl status`，看两个东西——

```bash
cat /root/backups/.offsite.json                                 # state 必须是 ok
ossutil ls oss://wat-backup-<你的bucket>/wat/ | grep -c 'oss://'          # 对象数要随备份增长
```

`.offsite.json` 存在的原因就是这个：把「静默成功」变成一条可读的状态。

## 5. 坑二：`ossutil config` 在非交互环境里静默失败

轮换 AK 时我用 `ossutil config --access-key-id … --access-key-secret …` 写配置，返回值 `rc=1` 但**没有任何报错，也没有写文件**。结果两次测试都在拿旧（已禁用）的 AK，得到：

```
Error: oss: service returned error: StatusCode=403, ErrorCode=InvalidAccessKeyId,
ErrorMessage="The OSS Access Key Id you provided is disabled."
```

我因此一度误判「新旧两把都被禁」，白折腾了一轮。

**正确做法**：直接改文件，别依赖 `ossutil config`：

```bash
python3 - "$AK" "$SK" <<'PY'
import sys
ak, sk = sys.argv[1], sys.argv[2]
p = "/root/.ossutilconfig"
lines = open(p).read().splitlines()
out = []
for l in lines:
    if l.startswith("accessKeyID"): l = "accessKeyID=" + ak
    elif l.startswith("accessKeySecret"): l = "accessKeySecret=" + sk
    out.append(l)
open(p, "w").write("\n".join(out) + "\n")
PY
grep -o "LTAI[A-Za-z0-9]*" /root/.ossutilconfig | head -1   # 确认写进去了
```

**改完必须立刻做一次真调用**（`ossutil ls` 或跑一次 `offsite-backup.sh`），不要只看返回码。

## 6. 恢复

```bash
# 列出本机备份
ls -lt /root/backups/wat-*.dump | head -3

# 停应用（避免恢复过程中继续写）
cd /root/work-as-team && docker compose stop app worker

# 恢复到库（先建空库最稳；演练用 -p drill 起一套独立的）
docker compose exec -T postgres psql -U wat -d wat \
  -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
docker compose exec -T postgres pg_restore -U wat -d wat --clean --if-exists \
  < /root/backups/wat-20261124-030000.dump

# 起回来并验
docker compose start app worker
curl -s localhost:8010/health | head -c 200
```

演练的完整判定（独立库 `wat_drill_*`、行数对账、恢复后跑冒烟）见 [backup-drill.md](backup-drill.md)。

## 7. 轮换 AK 的顺序（别搞反）

1. 控制台「创建 AccessKey」→ 得到新的一对；
2. 写到服务器 `/root/.ossutilconfig`（§5 的方式），`grep` 确认；
3. 跑一次 `bash scripts/offsite-backup.sh`，要 `[offsite] ok`；
4. **确认第 3 步真的用了新 key**（`ossutil ls` 正常）之后再禁用旧 AK；
5. 禁用后立刻再跑一次备份，仍 `ok` 才算换完。

顺序反了就会得到「两把都被禁、备份中断」的空档——这次差点就踩进去。
