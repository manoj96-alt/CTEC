// AZCO-I3 inventory read access for id-lifecycle-<env> (CDD-097 erratum E97-2
// s.4.2/s.4.9). Deployed into rg-noetva-<env> at I3-RT CP only, never by this
// source change. Exactly FOUR role assignments, each of a single-action READ role
// (lifecycle-identity.bicep `inventoryRoles`) at exactly one existing resource:
//   P-2 snet-postgres subnet           Microsoft.Network/virtualNetworks/subnets/read
//   P-3 PostgreSQL private DNS link    Microsoft.Network/privateDnsZones/virtualNetworkLinks/read
//   P-4 environment Key Vault          Microsoft.KeyVault/vaults/secrets/read (metadata, never values)
//   P-7 environment PostgreSQL server  Microsoft.DBforPostgreSQL/flexibleServers/configurations/read
// P-1/P-5/P-6 are actions of the lifecycle operator role, already assigned at the
// resource group by lifecycle-main.bicep. Nothing here writes to the referenced
// resources. E97-2 s.4.2.1: if ARM rejects the link as a role-assignment scope at
// I3-RT, the ONLY permitted change is the P-3 `scope` moving to its containing zone.
// Whether each scope and action behaves as documented is UNPROVEN until I3-RT V5.
metadata description = 'AZCO-I3 exact-scope inventory read assignments for id-lifecycle-<env> (E97-2 P-2/P-3/P-4/P-7)'

@description('The environment of this resource group (dev or demo)')
param environmentName string

@description('Principal ID of id-lifecycle-<environmentName>')
param lifecyclePrincipalId string

@description('lifecycle-identity.bicep output inventoryRoleIds {dnsLinkReader, pgConfigReader, secretMetadataReader, subnetReader}')
param inventoryRoleIds object

var assertOnlyDevDemo = contains(['dev', 'demo'], environmentName) ? true : fail('only dev and demo are within AZCO authority')
var p = 'noetva-${environmentName}-eus2'

resource postgresSubnet 'Microsoft.Network/virtualNetworks/subnets@2023-11-01' existing = {
  name: '${p}-vnet/snet-postgres'
}

resource privateDnsZone 'Microsoft.Network/privateDnsZones@2020-06-01' existing = {
  name: '${p}.postgres.database.azure.com'
}

resource privateDnsLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' existing = {
  parent: privateDnsZone
  name: '${p}-pg-dns-link'
}

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: '${p}-kv'
}

resource postgresServer 'Microsoft.DBforPostgreSQL/flexibleServers@2023-06-01-preview' existing = {
  name: '${p}-pg'
}

resource subnetRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: postgresSubnet
  name: guid(postgresSubnet.id, lifecyclePrincipalId, inventoryRoleIds.subnetReader)
  properties: { roleDefinitionId: inventoryRoleIds.subnetReader, principalId: lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}

resource dnsLinkRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: privateDnsLink
  name: guid(privateDnsLink.id, lifecyclePrincipalId, inventoryRoleIds.dnsLinkReader)
  properties: { roleDefinitionId: inventoryRoleIds.dnsLinkReader, principalId: lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}

resource secretMetadataRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: keyVault
  name: guid(keyVault.id, lifecyclePrincipalId, inventoryRoleIds.secretMetadataReader)
  properties: { roleDefinitionId: inventoryRoleIds.secretMetadataReader, principalId: lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}

resource pgConfigRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: postgresServer
  name: guid(postgresServer.id, lifecyclePrincipalId, inventoryRoleIds.pgConfigReader)
  properties: { roleDefinitionId: inventoryRoleIds.pgConfigReader, principalId: lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}

output environmentValidated bool = assertOnlyDevDemo
