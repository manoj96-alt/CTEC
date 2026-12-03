// Least-privilege Azure RBAC role assignments (Noetva D0 Section BD /
// I0-R1 Section 13). Never one identity with broad rights; never Owner
// assigned to a runtime identity.
metadata description = 'Least-privilege RBAC role assignments for Noetva'

@description('ACR resource ID')
param acrId string

@description('Key Vault resource ID')
param keyVaultId string

@description('Frontend managed identity principal ID')
param frontendPrincipalId string

@description('Backend managed identity principal ID')
param backendPrincipalId string

@description('Migration managed identity principal ID')
param migrationPrincipalId string

@description('Grant id-backend its named secrets (they must exist; CDD-096 s.10.1)')
param grantBackendSecrets bool

@description('Grant id-migration its named secret (it must exist; CDD-096 s.10.1)')
param grantMigrationSecrets bool

// Well-known built-in role definition IDs (stable across all Azure tenants).
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var keyVaultSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: last(split(acrId, '/'))
}

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: last(split(keyVaultId, '/'))
}

// ACR Pull: frontend, backend, migration -- pull only, never push (push is
// the build pipeline's own separate, narrower-scoped credential path).
resource acrPullFrontend 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acrId, frontendPrincipalId, acrPullRoleId)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: frontendPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource acrPullBackend 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acrId, backendPrincipalId, acrPullRoleId)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: backendPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource acrPullMigration 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acrId, migrationPrincipalId, acrPullRoleId)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: migrationPrincipalId
    principalType: 'ServicePrincipal'
  }
}

// Key Vault Secrets User at NAMED-SECRET scope only (CDD-096 s.10.1, D-3).
// No workload identity holds a vault-scope data role, so code deployed by the
// CI/CD pipeline can never read postgres-* or the verification DSN and
// fingerprint key. Frontend receives NO Key Vault access -- it has no runtime
// secret (Noetva D0 Section V: its OIDC config is build-time only).
//
// The CI/CD identity receives NO role here. Its least-privilege,
// resource-scoped authorization is cicd-authorization-main.bicep (CDD-096
// s.6); Contributor is never granted. Environments without that deployment
// (staging, prod) have no CI/CD Azure rights at all (fail closed).
var backendSecretNames = [
  'ctec-database-url'
  'ctec-runtime-handoff-key'
]
var migrationSecretNames = [
  'ctec-migration-database-url'
]

resource backendSecrets 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = [for name in backendSecretNames: {
  parent: keyVault
  name: name
}]

resource migrationSecrets 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = [for name in migrationSecretNames: {
  parent: keyVault
  name: name
}]

resource kvSecretsUserBackend 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (name, i) in backendSecretNames: if (grantBackendSecrets) {
  name: guid(keyVaultId, name, backendPrincipalId, keyVaultSecretsUserRoleId)
  scope: backendSecrets[i]
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRoleId)
    principalId: backendPrincipalId
    principalType: 'ServicePrincipal'
  }
}]

resource kvSecretsUserMigration 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (name, i) in migrationSecretNames: if (grantMigrationSecrets) {
  name: guid(keyVaultId, name, migrationPrincipalId, keyVaultSecretsUserRoleId)
  scope: migrationSecrets[i]
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRoleId)
    principalId: migrationPrincipalId
    principalType: 'ServicePrincipal'
  }
}]

output keyVaultSecretsUserRoleId string = keyVaultSecretsUserRoleId
