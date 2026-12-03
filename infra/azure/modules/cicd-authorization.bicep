// CDD-096 s.6 -- resource-scoped least-privilege assignments for
// noetva-<env>-eus2-id-cicd in its OWN environment resource group.
// Nothing here may name the db-verify or db-bootstrap jobs, or any identity
// other than id-backend / id-frontend / id-migration (and only under C-2).
// The only resource-group-scope grant is the read-only R-READ.
metadata description = 'Noetva CI/CD resource-scoped role assignments for one environment (CDD-096)'

@allowed(['dev', 'demo'])
param environmentName string

param readerRoleId string
param appDeployerRoleId string
param jobRunnerRoleId string
param jobStarterRoleId string
param environmentJoinRoleId string
param identityAssignRoleId string
param referenceReadRoleId string

param enableManagedEnvironmentJoin bool = false
param enableApplicationIdentityAssign bool = false
param enableSecretReferenceRead bool = false

// AcrPush (built-in): exactly registries/pull/read + registries/push/write --
// no delete, metadata (lock) write, credentials, tasks or import (CDD-096 s.8).
var acrPushRoleId = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '8311e382-0749-4cb8-b61a-304f252e45ec')

var prefix = 'noetva-${environmentName}-eus2'
var isDemo = environmentName == 'demo'

resource cicd 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${prefix}-id-cicd'
}

resource backend 'Microsoft.App/containerApps@2024-03-01' existing = {
  name: '${prefix}-backend'
}

resource frontend 'Microsoft.App/containerApps@2024-03-01' existing = {
  name: '${prefix}-frontend'
}

resource migrate 'Microsoft.App/jobs@2024-03-01' existing = {
  name: '${prefix}-migrate'
}

resource goldenRestore 'Microsoft.App/jobs@2024-03-01' existing = if (isDemo) {
  name: 'noetva-demo-eus2-golden-restore'
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: 'noetva${environmentName}eus2acr'
}

resource managedEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: '${prefix}-cae'
}

resource idBackend 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${prefix}-id-backend'
}

resource idFrontend 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${prefix}-id-frontend'
}

resource idMigration 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${prefix}-id-migration'
}

// Assignment names use the identity's resource ID (known at deployment start);
// the principal ID is resolved at run time.
var principalId = cicd.properties.principalId

// R-READ: the only resource-group-scope grant (read only).
resource readerAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, cicd.id, readerRoleId)
  properties: { roleDefinitionId: readerRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

// R-APP: backend and frontend apps only.
resource backendDeployer 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: backend
  name: guid(backend.id, cicd.id, appDeployerRoleId)
  properties: { roleDefinitionId: appDeployerRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

resource frontendDeployer 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: frontend
  name: guid(frontend.id, cicd.id, appDeployerRoleId)
  properties: { roleDefinitionId: appDeployerRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

// R-JOB: the migration job only.
resource migrateRunner 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: migrate
  name: guid(migrate.id, cicd.id, jobRunnerRoleId)
  properties: { roleDefinitionId: jobRunnerRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

// R-START: the Demo Golden restore job only (start, never write).
resource goldenRestoreStarter 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (isDemo) {
  scope: goldenRestore
  name: guid(goldenRestore.id, cicd.id, jobStarterRoleId)
  properties: { roleDefinitionId: jobStarterRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

// AcrPush on this environment's registry only.
resource registryPush 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, cicd.id, acrPushRoleId)
  properties: { roleDefinitionId: acrPushRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

// ---- conditional linked-access grants (C-1..C-3; default off) ---------------

resource environmentJoin 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (enableManagedEnvironmentJoin) {
  scope: managedEnvironment
  name: guid(managedEnvironment.id, cicd.id, environmentJoinRoleId)
  properties: { roleDefinitionId: environmentJoinRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

resource assignBackendIdentity 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (enableApplicationIdentityAssign) {
  scope: idBackend
  name: guid(idBackend.id, cicd.id, identityAssignRoleId)
  properties: { roleDefinitionId: identityAssignRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

resource assignFrontendIdentity 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (enableApplicationIdentityAssign) {
  scope: idFrontend
  name: guid(idFrontend.id, cicd.id, identityAssignRoleId)
  properties: { roleDefinitionId: identityAssignRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

resource assignMigrationIdentity 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (enableApplicationIdentityAssign) {
  scope: idMigration
  name: guid(idMigration.id, cicd.id, identityAssignRoleId)
  properties: { roleDefinitionId: identityAssignRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

resource backendSecretReferences 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (enableSecretReferenceRead) {
  scope: backend
  name: guid(backend.id, cicd.id, referenceReadRoleId)
  properties: { roleDefinitionId: referenceReadRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}

resource migrateSecretReferences 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (enableSecretReferenceRead) {
  scope: migrate
  name: guid(migrate.id, cicd.id, referenceReadRoleId)
  properties: { roleDefinitionId: referenceReadRoleId, principalId: principalId, principalType: 'ServicePrincipal' }
}
