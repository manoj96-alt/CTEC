// AZCO-I3 recovery-manifest containers (CDD-095 s.10.1/s.14.3; CDD-097 s.8 E-3/E-5).
// Deployed into rg-noetva-lifecycle at I3-RT CP only. Per environment:
//   container manifests-<env>   version-level immutability (UNLOCKED until the separately
//                               authorized CP-LOCK, H-16); no delete data action anywhere
//   id-hibernation-<env>        CREATE only (capture-once write; cannot read or delete)
//   id-lifecycle-<env>          READ only (the independent read-back by version, E-5)
// A Dev identity has no data access to Demo manifests, and vice versa.
metadata description = 'AZCO-I3 immutable per-environment manifest containers with exact-scope RBAC'

param storageAccountName string

@description('Per environment: {env, lifecyclePrincipalId, hibernationPrincipalId}')
param environmentPrincipals array

param evidenceReaderRoleId string
param evidenceCreatorRoleId string

@description('Manifest retention under version-level immutability (days)')
param manifestRetentionDays int = 90

var invalid = filter(environmentPrincipals, p => !contains(['dev', 'demo'], p.env))
var assertOnlyDevDemo = empty(invalid) ? true : fail('only dev and demo are within AZCO authority')

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageAccountName
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storageAccount
  name: 'default'
}

resource manifestContainers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [for p in environmentPrincipals: {
  parent: blobService
  name: 'manifests-${p.env}'
  properties: {
    publicAccess: 'None'
    immutableStorageWithVersioning: { enabled: true }
  }
}]

// Unlocked time-based retention; locking is CP-LOCK (H-16), never here.
resource manifestRetention 'Microsoft.Storage/storageAccounts/blobServices/containers/immutabilityPolicies@2023-05-01' = [for (p, i) in environmentPrincipals: {
  parent: manifestContainers[i]
  name: 'default'
  properties: {
    immutabilityPeriodSinceCreationInDays: manifestRetentionDays
    allowProtectedAppendWrites: false
  }
}]

resource manifestCreator 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: manifestContainers[i]
  name: guid(manifestContainers[i].id, p.hibernationPrincipalId, evidenceCreatorRoleId)
  properties: { roleDefinitionId: evidenceCreatorRoleId, principalId: p.hibernationPrincipalId, principalType: 'ServicePrincipal' }
}]

resource manifestReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: manifestContainers[i]
  name: guid(manifestContainers[i].id, p.lifecyclePrincipalId, evidenceReaderRoleId)
  properties: { roleDefinitionId: evidenceReaderRoleId, principalId: p.lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}]

output environmentsValidated bool = assertOnlyDevDemo
output manifestContainerNames array = [for (p, i) in environmentPrincipals: manifestContainers[i].name]
