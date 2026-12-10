# Official QQ Bot

## Install

From the repository root, follow the [Hatch setup](../README.md#install), then
run `hatch shell runtime`. In that shell:

```sh
cd qqbot
cp example.env .env
cp config_example.yaml config.yaml
```

And change the content in `.env` and `config.yaml`.


## Run

Run with `python main.py`.

## Active group push

Create `push_targets.yaml` next to `config.yaml`. Map aliases to the
`group_openid` from this bot's group event (not the numeric QQ group number):

```yaml
groups:
  test: "0123456789ABCDEF0123456789ABCDEF"
relay_url: https://bluefissure.cn/ffxiv
```

The bot must already be in the group, and the group owner must enable
「机器人主动在群聊内发言」. Commands send once and do not start or restart the
WebSocket bot:

```sh
python push_group.py --group test --text '公告'
python push_group.py --group test --markdown $'## 公告\n正文'
python push_group.py --group test --image map.jpg --link https://ff14.huijiwiki.com/
```

For an image, set `QBOT_RELAY_TOKEN` in the environment or in the private
`.push.env` file. The PNG or JPEG is uploaded to the image relay cache before
sending. `--link` is optional; when set, it must be permitted by the relay and
is attached to the image rather than shown as text.

The command prints the QQ message ID on success and exits nonzero on failure.
It does not retry a send if delivery is unknown.

### Sonar S-rank alerts

Run the shared hunt relay from the repository root. Select one group alias
and at least one FFXIV world ID. The official destination is separate from
the existing Sonar and Bird group and channel workers:

```sh
python -m utils.hunt_relay --source sonar --target official --group test --world 1044 --dry-run --duration 15
```

Dry runs read live reports and resolve matching hunts but do not log in to QQ,
write to Redis or the hunt log, or send messages. Setting up the listener does
not start anything automatically. To send after the group has opted in, run the
same command with `--send` instead of `--dry-run --duration 15`.

Only full-health S-rank hunts in the selected worlds qualify. Reports for the
same world, monster, and instance are deduplicated for one hour. Different
monsters, worlds, or instances are sent independently, with no per-group cooldown.
Failed reports are not queued for later delivery. Send mode requires Redis
as configured in the Sonar relay JSON.
The clickable map opens the original Sonar map through the existing image and
redirect relay.
