// Runtime identity of the read-only db-verify job (CDD-095 section 13.5 E6),
// deployed INTO the environment resource group (it is a permanent resource,
// section 9). It receives ONLY:
//   * AcrPull on this environment's registry (here);
//   * evidence-blob create on verify-evidence-<env> (lifecycle-state-storage);
//   * Key Vault Secrets User on exactly two secrets, ctec-verify-database-url
//     and ctec-verify-fingerprint-key, at SECRET scope (db-verify-deploy,
//     after the operator creates them under a SECRET authorization).
// It never receives access to ctec-database-url or ctec-migration-database-url,
// so it cannot obtain business-data write credentials.
metadata description = 'db-verify runtime identity with AcrPull only'

param namePrefix string
param location string
param tags object
param acrName string

var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

resource idDbVerify 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${namePrefix}-id-dbverify'
  location: location
  tags: tags
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: acrName
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, idDbVerify.id, acrPullRoleId)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: idDbVerify.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

output identityId string = idDbVerify.id
output principalId string = idDbVerify.properties.principalId
output clientId string = idDbVerify.properties.clientId
