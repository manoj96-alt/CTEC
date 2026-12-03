// Durable lifecycle state and verification evidence (CDD-095 sections 10.1,
// 10.2; B-02). One storage account, but strictly per-environment objects:
//   table     noetvalifecycle<env>        PROTECTED state row (trusted
//                                         fingerprint, integrity, READY,
//                                         reconciliation record): written ONLY
//                                         by id-lifecycle-<env> (CDD-096 s.9)
//   table     noetvaownership<env>        coordination (ownership) row:
//                                         lifecycle, verify-exec, CI/CD
//   container verify-evidence-<env>       db-verify evidence (version-level
//                                         immutability, UNLOCKED until the
//                                         separately authorized CP-LOCK, H-16)
// Every data-plane role is assigned at the exact table/container scope, so a
// Dev identity has no data access to Demo state or evidence. Shared-key
// access is disabled: only Entra (RBAC) data access is possible.
metadata description = 'AZCO lifecycle state tables and evidence containers with per-environment RBAC'

param namePrefix string
param location string
param tags object
param logAnalyticsWorkspaceId string

@description('Per environment: {env, lifecyclePrincipalId, verifyExecPrincipalId, cicdPrincipalId, dbverifyPrincipalId}')
param environmentPrincipals array

param tableWriterRoleId string
param tableReaderRoleId string
param evidenceReaderRoleId string
param evidenceCreatorRoleId string

@description('Evidence retention under version-level immutability (days)')
param evidenceRetentionDays int = 90

var storageAccountName = take(replace('noetva${namePrefix}lcst', '-', ''), 24)

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageAccountName
  location: location
  tags: tags
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    defaultToOAuthAuthentication: true
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Enabled'
    accessTier: 'Hot'
    immutableStorageWithVersioning: { enabled: true }
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storageAccount
  name: 'default'
  properties: {
    isVersioningEnabled: true
  }
}

resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' = {
  parent: storageAccount
  name: 'default'
}

resource tables 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = [for p in environmentPrincipals: {
  parent: tableService
  name: 'noetvalifecycle${p.env}'
}]

resource ownershipTables 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = [for p in environmentPrincipals: {
  parent: tableService
  name: 'noetvaownership${p.env}'
}]

resource evidenceContainers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [for p in environmentPrincipals: {
  parent: blobService
  name: 'verify-evidence-${p.env}'
  properties: {
    publicAccess: 'None'
    immutableStorageWithVersioning: { enabled: true }
  }
}]

// Unlocked time-based retention; locking is CP-LOCK (H-16), never here.
resource evidenceRetention 'Microsoft.Storage/storageAccounts/blobServices/containers/immutabilityPolicies@2023-05-01' = [for (p, i) in environmentPrincipals: {
  parent: evidenceContainers[i]
  name: 'default'
  properties: {
    immutabilityPeriodSinceCreationInDays: evidenceRetentionDays
    allowProtectedAppendWrites: false
  }
}]

// ---- per-environment data-plane RBAC at exact object scope ---------------

// State table: id-lifecycle-<env> is the ONLY writer; the verification
// executor and the CI/CD identity can only read it (CDD-096 s.9.1).
resource tableLifecycle 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: tables[i]
  name: guid(tables[i].id, p.lifecyclePrincipalId, tableWriterRoleId)
  properties: { roleDefinitionId: tableWriterRoleId, principalId: p.lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}]

resource tableVerifyExec 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: tables[i]
  name: guid(tables[i].id, p.verifyExecPrincipalId, tableReaderRoleId)
  properties: { roleDefinitionId: tableReaderRoleId, principalId: p.verifyExecPrincipalId, principalType: 'ServicePrincipal' }
}]

resource tableCicd 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: tables[i]
  name: guid(tables[i].id, p.cicdPrincipalId, tableReaderRoleId)
  properties: { roleDefinitionId: tableReaderRoleId, principalId: p.cicdPrincipalId, principalType: 'ServicePrincipal' }
}]

// Ownership table: coordination only; the deployment identity may take DEPLOY
// ownership (CDD-095 s.12.6), so all three participants write it.
resource ownershipLifecycle 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: ownershipTables[i]
  name: guid(ownershipTables[i].id, p.lifecyclePrincipalId, tableWriterRoleId)
  properties: { roleDefinitionId: tableWriterRoleId, principalId: p.lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}]

resource ownershipVerifyExec 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: ownershipTables[i]
  name: guid(ownershipTables[i].id, p.verifyExecPrincipalId, tableWriterRoleId)
  properties: { roleDefinitionId: tableWriterRoleId, principalId: p.verifyExecPrincipalId, principalType: 'ServicePrincipal' }
}]

resource ownershipCicd 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: ownershipTables[i]
  name: guid(ownershipTables[i].id, p.cicdPrincipalId, tableWriterRoleId)
  properties: { roleDefinitionId: tableWriterRoleId, principalId: p.cicdPrincipalId, principalType: 'ServicePrincipal' }
}]

resource evidenceCreator 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: evidenceContainers[i]
  name: guid(evidenceContainers[i].id, p.dbverifyPrincipalId, evidenceCreatorRoleId)
  properties: { roleDefinitionId: evidenceCreatorRoleId, principalId: p.dbverifyPrincipalId, principalType: 'ServicePrincipal' }
}]

resource evidenceReaderLifecycle 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: evidenceContainers[i]
  name: guid(evidenceContainers[i].id, p.lifecyclePrincipalId, evidenceReaderRoleId)
  properties: { roleDefinitionId: evidenceReaderRoleId, principalId: p.lifecyclePrincipalId, principalType: 'ServicePrincipal' }
}]

resource evidenceReaderVerifyExec 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (p, i) in environmentPrincipals: {
  scope: evidenceContainers[i]
  name: guid(evidenceContainers[i].id, p.verifyExecPrincipalId, evidenceReaderRoleId)
  properties: { roleDefinitionId: evidenceReaderRoleId, principalId: p.verifyExecPrincipalId, principalType: 'ServicePrincipal' }
}]

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: storageAccount
  name: 'diag-to-log-analytics'
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    metrics: [
      { category: 'Transaction', enabled: true }
    ]
  }
}

output storageAccountName string = storageAccount.name
output blobEndpoint string = storageAccount.properties.primaryEndpoints.blob
output tableNames array = [for (p, i) in environmentPrincipals: tables[i].name]
output evidenceContainerNames array = [for (p, i) in environmentPrincipals: evidenceContainers[i].name]
