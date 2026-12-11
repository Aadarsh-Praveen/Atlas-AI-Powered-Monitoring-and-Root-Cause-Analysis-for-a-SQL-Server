// infra/modules/network.bicep: the network around prod-sql-01.
//
// Creates:
//   - a network security group (NSG): the cloud firewall for the subnet
//   - a virtual network with one subnet, protected by that NSG
//   - OPTIONAL (Phase 7, atlasSubnetPrefix set): a second subnet for Atlas's Container Apps
//     environment, and one NSG rule letting ONLY that subnet reach SQL Server on 1433
//   - a static public IP with a DNS label, so the VM has a stable name:
//       <dnsLabel>.<region>.cloudapp.azure.com
//   (production: shoplite-aadarsh.northcentralus.cloudapp.azure.com)
//
// What the internet can reach (everything else is blocked):
//   443  HTTPS   from anywhere   -> Caddy -> the ShopLite API
//   80   HTTP    from anywhere   -> only so Let's Encrypt can issue and renew
//                                   the certificate; Caddy redirects the rest
//   3389 RDP     from YOUR IP    -> remote desktop for administration
//   1433 SQL     never           -> SQL Server is local-only (see sql-vm.bicep)
//   (inside the virtual network, with atlasSubnetPrefix set: 1433 from the Atlas subnet only,
//    for Atlas's read-only atlas_reader login; nothing else in or outside the VNet)
//
// Windows Firewall on the VM mirrors these rules (server/vm-setup/
// 04-configure-firewall.ps1): two layers of the same protection.
//
// Rule order matters: Azure evaluates NSG rules from the LOWEST priority
// number up and stops at the first match, and allows 100 to 4096 (a 90 was
// refused at validation, 2026-12-11). So:
//   150  Allow-SQL-From-Atlas-Subnet  (only with atlasSubnetPrefix: that /27, snet-sql, TCP 1433)
//   200  Deny-SQL-Inbound             (1433 from anywhere else)
// The rules numbered 110-130 allow only 443, 80 and 3389, never 1433. THE RULE: nothing
// below 200 may allow 1433 except the Atlas rule; any new allow rule goes above 200 (or must
// not include 1433), or it would open the database port before the deny. A what-if shows it.

@description('Azure region for every resource in this module.')
param location string

@description('Tags applied to every resource (project, env, app).')
param tags object

@description('Base name used for the network resources, e.g. prod-sql-01.')
param vmName string

@description('DNS label for the public IP: <dnsLabel>.<region>.cloudapp.azure.com. Lowercase letters, digits, and hyphens; must be unique in the region.')
@minLength(3)
@maxLength(63)
param dnsLabel string

@description('Your own public IP address in CIDR form (e.g. 203.0.113.25/32). Only this address may use RDP.')
param rdpSourceAddressPrefix string

@description('Address space for the virtual network.')
param vnetAddressPrefix string = '10.10.0.0/16'

@description('Address range for the VM subnet (inside the virtual network).')
param subnetAddressPrefix string = '10.10.1.0/24'

@description('Phase 7: address range for the Atlas Container Apps subnet, a /27 inside vnetAddressPrefix (e.g. 10.10.2.0/27). Empty = no Atlas subnet and no 1433 rule.')
param atlasSubnetPrefix string = ''

var nsgName = 'nsg-${vmName}'
var vnetName = 'vnet-shoplite-prod'
var subnetName = 'snet-sql'
var publicIpName = 'pip-${vmName}'
var atlasEnabled = !empty(atlasSubnetPrefix)
var atlasSubnetName = 'snet-atlas'

// The one rule that lets anything reach 1433 (only with atlasSubnetPrefix set).
var atlasSqlRule = {
  name: 'Allow-SQL-From-Atlas-Subnet'
  properties: {
    description: 'Atlas (Phase 7) reads SQL Server as atlas_reader from its Container Apps subnet only.'
    priority: 150                 // before Deny-SQL-Inbound (200); the range starts at 100
    direction: 'Inbound'
    access: 'Allow'
    protocol: 'Tcp'
    sourceAddressPrefix: atlasSubnetPrefix
    sourcePortRange: '*'
    destinationAddressPrefix: subnetAddressPrefix
    destinationPortRange: '1433'
  }
}

// The Atlas subnet: dedicated to the Container Apps environment (workload profiles),
// which requires it to be delegated to Microsoft.App/environments and at least a /27.
// No NSG of its own: the rule above, on snet-sql's NSG, is what limits it.
var atlasSubnet = {
  name: atlasSubnetName
  properties: {
    addressPrefix: atlasSubnetPrefix
    delegations: [
      {
        name: 'Microsoft.App.environments'
        properties: {
          serviceName: 'Microsoft.App/environments'
        }
      }
    ]
  }
}

// -----------------------------------------------------------------------------
// Network security group. Lower priority numbers are checked first and the
// first matching rule wins, so the deny for 1433 comes first. Azure's
// built-in default rules (priority 65000+) deny all other inbound traffic
// from the internet.
// -----------------------------------------------------------------------------
resource nsg 'Microsoft.Network/networkSecurityGroups@2023-09-01' = {
  name: nsgName
  location: location
  tags: tags
  properties: {
    securityRules: concat(atlasEnabled ? [ atlasSqlRule ] : [], [
      {
        // The default rules would already block 1433 from the internet (and AllowVnetInBound at
        // 65000 would let the VNet in): this deny makes it explicit, before any of them. At 200,
        // after the Atlas exception (150); an allow rule added below 200 that includes 1433 (for
        // example a broad "allow all from my IP") would win, so new allow rules go above 200.
        // It also documents the decision on the portal's NSG page.
        name: 'Deny-SQL-Inbound'
        properties: {
          description: 'SQL Server is never reachable from outside the VM (except Atlas\'s subnet, rule 150); the API connects locally.'
          priority: 200
          direction: 'Inbound'
          access: 'Deny'
          protocol: 'Tcp'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '1433'
        }
      }
      {
        name: 'Allow-HTTPS-Inbound'
        properties: {
          description: 'HTTPS to Caddy, which forwards to the ShopLite API on 127.0.0.1:8000.'
          priority: 110
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '443'
        }
      }
      {
        name: 'Allow-HTTP-Inbound'
        properties: {
          description: 'Let\'s Encrypt certificate challenges only; Caddy redirects all other HTTP to HTTPS.'
          priority: 120
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '80'
        }
      }
      {
        name: 'Allow-RDP-From-Owner'
        properties: {
          description: 'Remote desktop from the owner\'s public IP only. Update rdpSourceAddressPrefix and redeploy if your IP changes.'
          priority: 130
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: rdpSourceAddressPrefix
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '3389'
        }
      }
    ])
  }
}

// -----------------------------------------------------------------------------
// Virtual network with one subnet (two with atlasSubnetPrefix). The NSG is
// attached to snet-sql, so it protects every machine placed there (just the VM).
// Subnets are listed INLINE: a deployment makes the VNet match this list, so the
// Atlas subnet must live here, never be added by hand.
// -----------------------------------------------------------------------------
resource vnet 'Microsoft.Network/virtualNetworks@2023-09-01' = {
  name: vnetName
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        vnetAddressPrefix
      ]
    }
    subnets: concat([
      {
        // snet-sql FIRST, always (the VM's subnet); the outputs below use names, not positions.
        name: subnetName
        properties: {
          addressPrefix: subnetAddressPrefix
          networkSecurityGroup: {
            id: nsg.id
          }
        }
      }
    ], atlasEnabled ? [ atlasSubnet ] : [])
  }
}

// -----------------------------------------------------------------------------
// Public IP. Standard SKU + Static: the address never changes while the
// resource exists (even when the VM is deallocated), and Standard IPs are
// closed by default, so only what the NSG allows gets through.
// -----------------------------------------------------------------------------
resource publicIp 'Microsoft.Network/publicIPAddresses@2023-09-01' = {
  name: publicIpName
  location: location
  tags: tags
  sku: {
    name: 'Standard'
    tier: 'Regional'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
    publicIPAddressVersion: 'IPv4'
    dnsSettings: {
      domainNameLabel: dnsLabel
    }
  }
}

// Subnet IDs are built BY NAME, never read by position (subnets[0], subnets[1]): Azure doesn't
// promise to return the subnets in template order, and a what-if (2026-12-11) showed snet-atlas at
// index 0, which would have moved the VM's NIC onto the Atlas subnet. snet-sql still stays first in
// the list above, but nothing depends on that.
@description('Resource ID of the VM subnet (snet-sql), by name.')
output subnetId string = resourceId('Microsoft.Network/virtualNetworks/subnets', vnet.name, subnetName)

@description('Resource ID of the public IP (attached to the VM\'s network card).')
output publicIpId string = publicIp.id

@description('The VM\'s public DNS name, used by Caddy, Vercel, and RDP.')
output fqdn string = publicIp.properties.dnsSettings.fqdn

@description('Name of the network security group.')
output nsgName string = nsg.name

@description('Resource ID of the Atlas subnet (Phase 7), or empty when atlasSubnetPrefix is empty.')
output atlasSubnetId string = atlasEnabled ? resourceId('Microsoft.Network/virtualNetworks/subnets', vnet.name, atlasSubnetName) : ''
