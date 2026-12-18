#!/usr/bin/env bash
# One-off CheerApp load test on AWS: a server machine (Postgres + Redis + the API image with
# CHEERAPP_WORKERS processes) and a simulator machine, in one subnet of the default VPC.
# Everything is tagged cheerapp-loadtest and deleted at the end (also on failure).
#
#   loadtest/aws_run.sh up        # create both machines, install, ship the image
#   loadtest/aws_run.sh run ARGS  # run sim.py on the simulator machine against the server
#   loadtest/aws_run.sh down      # terminate machines, delete security group and key pair
#
# Cost: two c7g.2xlarge on demand (~$0.29/h each in us-east-1; Tel Aviv a little more) for as
# long as they run, plus a few cents of disk. Run `down` when done.
set -euo pipefail

TYPE="${TYPE:-c7g.2xlarge}"
WORKERS="${WORKERS:-6}"
NAME=cheerapp-loadtest
DIR="$(cd "$(dirname "$0")" && pwd)"
STATE="${STATE_DIR:-$DIR/.aws}"
KEY="$STATE/$NAME.pem"
mkdir -p "$STATE"
SSH_OPTS=(-i "$KEY" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$STATE/known_hosts" -o ConnectTimeout=10)

ids() { aws ec2 describe-instances --filters "Name=tag:Name,Values=$NAME-*" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
          --query "Reservations[].Instances[].InstanceId" --output text; }
ip_of() { aws ec2 describe-instances --filters "Name=tag:Name,Values=$NAME-$1" "Name=instance-state-name,Values=running" \
          --query "Reservations[0].Instances[0].$2" --output text; }
on() { local host="$1"; shift; ssh "${SSH_OPTS[@]}" "ec2-user@$host" "$@"; }

up() {
  local vpc subnet sg ami myip
  vpc=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query "Vpcs[0].VpcId" --output text)
  subnet=$(aws ec2 describe-subnets --filters "Name=vpc-id,Values=$vpc" Name=default-for-az,Values=true \
             --query "sort_by(Subnets,&AvailabilityZone)[0].SubnetId" --output text)
  ami=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64 --query Parameter.Value --output text)
  myip=$(curl -s https://checkip.amazonaws.com)

  [ -f "$KEY" ] || { aws ec2 create-key-pair --key-name "$NAME" --key-type ed25519 --query KeyMaterial --output text > "$KEY"; chmod 600 "$KEY"; }
  sg=$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$NAME" "Name=vpc-id,Values=$vpc" --query "SecurityGroups[0].GroupId" --output text)
  if [ "$sg" = "None" ]; then
    sg=$(aws ec2 create-security-group --group-name "$NAME" --description "CheerApp load test (temporary)" --vpc-id "$vpc" --query GroupId --output text)
    aws ec2 authorize-security-group-ingress --group-id "$sg" --protocol tcp --port 22 --cidr "$myip/32" >/dev/null
    aws ec2 authorize-security-group-ingress --group-id "$sg" --protocol tcp --port 0-65535 --source-group "$sg" >/dev/null
  fi
  for role in server sim; do
    aws ec2 run-instances --image-id "$ami" --instance-type "$TYPE" --key-name "$NAME" --security-group-ids "$sg" --subnet-id "$subnet" \
      --block-device-mappings 'DeviceName=/dev/xvda,Ebs={VolumeSize=20,VolumeType=gp3,DeleteOnTermination=true}' \
      --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME-$role}]" "ResourceType=volume,Tags=[{Key=Name,Value=$NAME-$role}]" \
      --query "Instances[0].InstanceId" --output text
  done
  aws ec2 wait instance-running --instance-ids $(ids)
  local server sim
  server=$(ip_of server PublicIpAddress); sim=$(ip_of sim PublicIpAddress)
  for h in "$server" "$sim"; do until on "$h" true 2>/dev/null; do sleep 5; done; done

  echo "== server: docker, Postgres, Redis"
  on "$server" 'sudo dnf -q -y install docker >/dev/null && sudo systemctl start docker && sudo docker network create lt >/dev/null &&
    sudo docker run -d --name db --network lt -e POSTGRES_USER=cheerapp -e POSTGRES_PASSWORD=lt -e POSTGRES_DB=cheerapp postgres:16-alpine >/dev/null &&
    sudo docker run -d --name redis --network lt redis:7-alpine redis-server --save "" --appendonly no >/dev/null'
  echo "== server: API image (built for arm64 locally)"
  (cd "$DIR/.." && docker buildx build --platform linux/arm64 -f backend/Dockerfile -t cheerapp-api:loadtest --load . >/dev/null)
  docker save cheerapp-api:loadtest | gzip | on "$server" 'gunzip | sudo docker load >/dev/null'
  on "$server" "sleep 5; sudo docker run -d --name api --network lt -p 5200:5100 --ulimit nofile=200000:200000 \
    -e CHEERAPP_ENV=dev -e CHEERAPP_DATABASE_URL=postgresql+asyncpg://cheerapp:lt@db:5432/cheerapp \
    -e CHEERAPP_REDIS_URL=redis://redis:6379/0 -e CHEERAPP_WORKERS=$WORKERS \
    -e CHEERAPP_BOOTSTRAP_ADMINS=972547799979 -e CHEERAPP_META_BOT_MOBILE=972500000001 cheerapp-api:loadtest >/dev/null"

  echo "== simulator: Python + sim.py"
  on "$sim" 'sudo dnf -q -y install python3.11 python3.11-pip >/dev/null && python3.11 -m pip -q install --user aiohttp uvloop >/dev/null &&
    sudo sysctl -q -w net.ipv4.ip_local_port_range="1024 65000" net.core.somaxconn=8192'
  scp "${SSH_OPTS[@]}" -q "$DIR/sim.py" "ec2-user@$sim:sim.py"
  local priv; priv=$(ip_of server PrivateIpAddress)
  for _ in $(seq 30); do on "$sim" "curl -s -o /dev/null -w '%{http_code}' http://$priv:5200/time" 2>/dev/null | grep -q 200 && break; sleep 3; done
  echo "ready: server $priv (workers $WORKERS), simulator $sim"
}

run() {
  local server sim priv
  server=$(ip_of server PublicIpAddress); sim=$(ip_of sim PublicIpAddress); priv=$(ip_of server PrivateIpAddress)
  scp "${SSH_OPTS[@]}" -q "$DIR/sim.py" "ec2-user@$sim:sim.py"  # latest copy
  # Sample the server's CPU and memory every 10 s alongside the run.
  on "$server" 'nohup sh -c "while true; do echo \$(date +%s) \$(sudo docker stats --no-stream --format \"{{.Name}}={{.CPUPerc}},{{.MemUsage}}\" | tr \"\n\" \" \"); sleep 10; done" > stats.log 2>&1 &'
  on "$sim" "ulimit -n \$(ulimit -Hn); python3.11 sim.py --base http://$priv:5200 --allow-host $priv --workers 6 --out result.json $*" || true
  on "$server" 'pkill -f "docker stats" || true; pkill -f "sleep 10" || true'
  scp "${SSH_OPTS[@]}" -q "ec2-user@$sim:result.json" "$STATE/result.json" || true
  scp "${SSH_OPTS[@]}" -q "ec2-user@$server:stats.log" "$STATE/stats.log" || true
}

down() {
  local vpc sg instances
  instances=$(ids)
  if [ -n "$instances" ]; then
    aws ec2 terminate-instances --instance-ids $instances >/dev/null
    aws ec2 wait instance-terminated --instance-ids $instances
  fi
  vpc=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query "Vpcs[0].VpcId" --output text)
  sg=$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$NAME" "Name=vpc-id,Values=$vpc" --query "SecurityGroups[0].GroupId" --output text)
  [ "$sg" != "None" ] && aws ec2 delete-security-group --group-id "$sg"
  aws ec2 delete-key-pair --key-name "$NAME" >/dev/null 2>&1 || true
  rm -f "$KEY"
  echo "deleted: instances [$instances], security group $sg, key pair $NAME"
}

"${1:-}" "${@:2}"
