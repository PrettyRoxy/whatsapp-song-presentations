#!/usr/bin/env bash
# Create the Azure VM that runs the song container (Azure for Students).
#
#   AZ_SSH_PUBKEY=~/.ssh/songs_key.pub deploy/azure-provision.sh
#
# Tries each VM size in each region until one is created (Students
# subscriptions often hit capacity/quota errors in some regions), then prints
# the public IP. Only SSH (22) is opened. First boot runs
# deploy/azure-cloud-init.yml (swap + Docker), which takes a few minutes.
#
# Env (all optional except AZ_SSH_PUBKEY):
#   AZ_SUBSCRIPTION  default "Azure for Students" (always set explicitly: the
#                    az default subscription may be a different one)
#   AZ_RESOURCE_GROUP default songs-rg
#   AZ_VM_NAME       default songs-vm
#   AZ_SIZES         default "Standard_B2ats_v2 Standard_B1s"
#   AZ_REGIONS       default "eastus2 centralus westus2 westus3 northeurope westeurope uksouth"
#   AZ_ADMIN_USER    default azureuser (cloud-init assumes azureuser)
set -euo pipefail

: "${AZ_SSH_PUBKEY:?Set AZ_SSH_PUBKEY to your SSH public key file (e.g. ~/.ssh/songs_key.pub)}"
SUBSCRIPTION="${AZ_SUBSCRIPTION:-Azure for Students}"
RG="${AZ_RESOURCE_GROUP:-songs-rg}"
VM="${AZ_VM_NAME:-songs-vm}"
read -r -a SIZES <<< "${AZ_SIZES:-Standard_B2ats_v2 Standard_B1s}"
read -r -a REGIONS <<< "${AZ_REGIONS:-eastus2 centralus westus2 westus3 northeurope westeurope uksouth}"
ADMIN="${AZ_ADMIN_USER:-azureuser}"
PUBKEY="${AZ_SSH_PUBKEY/#\~/$HOME}"
IMAGE="Canonical:ubuntu-24_04-lts:server:latest"
CLOUD_INIT="$(cd "$(dirname "$0")" && pwd)/azure-cloud-init.yml"

[[ -f "$PUBKEY" ]] || { echo "No such public key: $PUBKEY" >&2; exit 1; }
[[ "$ADMIN" == azureuser ]] || echo "NOTE: azure-cloud-init.yml adds 'azureuser' to the docker group; edit it for '$ADMIN'."

az account set --subscription "$SUBSCRIPTION"
echo "Subscription: $(az account show --query name -o tsv)"

if [[ "$(az group exists --name "$RG")" != true ]]; then
  az group create --name "$RG" --location "${REGIONS[0]}" --output none
fi

if az vm show --resource-group "$RG" --name "$VM" --output none 2>/dev/null; then
  echo "VM $VM already exists in $RG."
else
  created=""
  for size in "${SIZES[@]}"; do
    for region in "${REGIONS[@]}"; do
      echo "Trying $size in $region..."
      # Region-suffixed network names so a failed attempt never blocks the next region.
      if az vm create \
          --resource-group "$RG" --name "$VM" --location "$region" --size "$size" \
          --image "$IMAGE" --admin-username "$ADMIN" --ssh-key-values "$PUBKEY" \
          --custom-data "$CLOUD_INIT" \
          --vnet-name "$VM-vnet-$region" --subnet default --nsg "$VM-nsg-$region" --nsg-rule SSH \
          --public-ip-address "$VM-ip-$region" --public-ip-sku Standard \
          --os-disk-size-gb 30 --storage-sku StandardSSD_LRS \
          --output none; then
        created="$size in $region"
        break 2
      fi
      echo "  failed; cleaning up partial resources from this attempt"
      az vm delete --resource-group "$RG" --name "$VM" --yes --output none 2>/dev/null || true
      az network nic delete --resource-group "$RG" --name "${VM}VMNic" --output none 2>/dev/null || true
      az network public-ip delete --resource-group "$RG" --name "$VM-ip-$region" --output none 2>/dev/null || true
      az network nsg delete --resource-group "$RG" --name "$VM-nsg-$region" --output none 2>/dev/null || true
      az network vnet delete --resource-group "$RG" --name "$VM-vnet-$region" --output none 2>/dev/null || true
    done
  done
  [[ -n "$created" ]] || { echo "No size/region combination succeeded. Try other AZ_REGIONS." >&2; exit 1; }
  echo "Created $VM ($created)."
fi

ip="$(az vm show --show-details --resource-group "$RG" --name "$VM" --query publicIps --output tsv)"
cat <<EOF
Public IP: $ip
Wait for first-boot setup, then deploy:
  ssh -i <private key> $ADMIN@$ip 'cloud-init status --wait && test -f /var/lib/cloud/instance/songs-ready && echo ready'
  SONGS_HOST=$ADMIN@$ip SONGS_SSH_KEY=<private key> deploy/deploy.sh
EOF
