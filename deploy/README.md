# Deploy to a free Oracle VM with k3s

The public page is read-only: visitors see cases but cannot approve or reject them. It is plain HTTP, so
nothing secret travels over it. Jaeger, Postgres, Redis and Kafka are not reachable from outside.

## Once, in the Oracle console
1. Create an Always Free account (it normally asks for a card to verify you).
2. Create an Ubuntu VM, shape VM.Standard.A1.Flex, 2 OCPUs and 12 GB, and add your SSH key.
3. In the subnet's security list, allow incoming TCP port 80.

The free allowance has changed before, and Oracle can reclaim idle free VMs: check the current terms.

## On the VM
    sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT && sudo netfilter-persistent save
    curl -sfL https://get.k3s.io | sh -

## On your Mac, in the project folder
Set `VM=ubuntu@<the VM's public IP>`, then build an ARM image and copy it over (no registry needed):

    docker build --platform linux/arm64 -t aml-investigator:deploy .
    docker save aml-investigator:deploy | gzip | ssh $VM 'gunzip | sudo k3s ctr images import -'
    scp deploy/k3s.yaml schema.sql $VM:

## On the VM again
    sudo k3s kubectl create namespace aml
    sudo k3s kubectl -n aml create configmap aml-schema --from-file=schema.sql
    sudo k3s kubectl -n aml apply -f k3s.yaml
    sudo k3s kubectl -n aml get pods

Then open `http://<public IP>/`. It replays the synthetic demo; cases appear within a minute or two.

## Optional: a real model
Without it, cases only collect evidence. With it, the daily cap is 40 model calls. Type the key when asked,
so it never lands in a file or your shell history:

    read -s LLM_API_KEY
    sudo k3s kubectl -n aml create secret generic aml-llm --from-literal=LLM_API_KEY="$LLM_API_KEY" \
      --from-literal=LLM_BASE_URL=https://openrouter.ai/api/v1 --from-literal=LLM_MODEL=<model id>
    sudo k3s kubectl -n aml rollout restart deployment/investigator

Existing cases are kept. To have them judged again: `down` the data with
`sudo k3s kubectl delete namespace aml` and repeat the steps above.

## Login
The `gateway` service is not part of this setup: the page is read-only and plain HTTP, and
logging in needs HTTPS.

## Monitoring
Prometheus and Grafana are not part of this k3s setup yet; they run with Docker Compose only.

## Traces
    ssh -L 16686:localhost:16686 $VM sudo k3s kubectl -n aml port-forward svc/jaeger 16686
Then open http://localhost:16686.
