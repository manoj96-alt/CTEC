// AZCO-I3 hibernation identity per environment (CDD-095 s.10.2/s.10.3 as amended by
// CDD-097 s.14 and erratum E97-1). Deployed at I3-RT CP only, never by this source change.
//
// One file, three deployment parts (each instantiated by lifecycle-main.bicep at
// the scope it needs; the parts never overlap):
//   part = 'identity'     rg-noetva-lifecycle: id-hibernation-<env> + its workflow-bound
//                         federated credentials + the custom roles below
//   part = 'environment'  rg-noetva-<env>: the hibernation role at the RG and the
//                         resource-scoped grants (subnet join, identity assign for
//                         frontend/backend/migration ONLY, migration alert, workspace
//                         shared key (H-15), registry metadata for the digest locks)
//   part = 'storage'      rg-noetva-lifecycle: OWNERSHIP table writer, STATE table
//                         READER (CDD-096 s.9.1: id-lifecycle is the sole state writer)
//
// Never granted: any Microsoft.Authorization action; any delete on PostgreSQL,
// network, Key Vault, registry, identity, storage, Log Analytics or the resource
// group; jobs/start; listSecrets; flexibleServers/write; assign/action on
// id-dbverify (E97-1 AM-3: the operator redeploys db-verify at the access checkpoint).
// Whether each CLI command maps to exactly these actions is UNPROVEN until I3-RT V5.
metadata description = 'AZCO-I3 per-environment hibernation identity, roles and exact-scope grants'

@allowed([
  'identity'
  'environment'
  'storage'
])
param part string

param namePrefix string = 'noetva-lifecycle-eus2'
param location string = 'eastus2'
param tags object = {}
param githubRepository string = ''

@description('Immutable GitHub OIDC subject prefix (CDD-096 s.7.1)')
param githubOidcSubjectPrefix string = ''

@description('Lifecycle-managed environments (subset of dev, demo)')
param environments array = []

@description('part=environment: the environment of this resource group')
param environmentName string = ''

@description('part=environment|storage: per environment {env, principalId}')
param hibernationPrincipals array = []

@description('part=environment: role definition IDs from part=identity')
param roleIds object = {}

@description('part=storage: lifecycle storage account and the table roles')
param storageAccountName string = ''
param tableWriterRoleId string = ''
param tableReaderRoleId string = ''

var invalid = filter(environments, e => !contains(['dev', 'demo'], e))
var assertOnlyDevDemo = empty(invalid) && (empty(environmentName) || contains(['dev', 'demo'], environmentName)) ? true : fail('only dev and demo are within AZCO authority')

// ---------------------------------------------------------------- part: identity

resource idHibernation 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for env in (part == 'identity' ? environments : []): {
  name: '${namePrefix}-id-hibernation-${env}'
  location: location
  tags: tags
}]

// Workflow files whose jobs may act as id-hibernation-<env> (CDD-097 s.14).
var hibernationWorkflowFiles = [
  'azure-lifecycle-hibernate.yml'
  'azure-lifecycle-resume.yml'
]
var idHibernationCredentials = flatten(map(range(0, length(part == 'identity' ? environments : [])), i => map(hibernationWorkflowFiles, wf => {
  index: i
  env: environments[i]
  workflow: wf
})))

@batchSize(1)
resource idHibernationFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = [for c in idHibernationCredentials: {
  parent: idHibernation[c.index]
  name: 'gh-${c.env}-${replace(c.workflow, '.yml', '')}'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: '${githubOidcSubjectPrefix}:environment:${c.env}:job_workflow_ref:${githubRepository}/.github/workflows/${c.workflow}@refs/heads/main'
    audiences: ['api://AzureADTokenExchange']
  }
}]

var hibernationRoles = {
  operator: {
    name: 'Noetva AZCO Hibernation Operator'
    description: 'Ephemeral tier only (rg scope): app/job/environment/certificate lifecycle, the Resume deployment, PostgreSQL start/stop, diagnostic settings. No Authorization, no persistent-resource delete, no job start, no listSecrets.'
    actions: [
      'Microsoft.App/containerApps/read'
      'Microsoft.App/containerApps/write'
      'Microsoft.App/containerApps/delete'
      'Microsoft.App/containerApps/revisions/read'
      'Microsoft.App/jobs/read'
      'Microsoft.App/jobs/write'
      'Microsoft.App/jobs/delete'
      'Microsoft.App/jobs/executions/read'
      'Microsoft.App/managedEnvironments/read'
      'Microsoft.App/managedEnvironments/write'
      'Microsoft.App/managedEnvironments/delete'
      'Microsoft.App/managedEnvironments/join/action'
      'Microsoft.App/managedEnvironments/managedCertificates/read'
      'Microsoft.App/managedEnvironments/managedCertificates/write'
      'Microsoft.App/managedEnvironments/managedCertificates/delete'
      'Microsoft.Resources/deployments/read'
      'Microsoft.Resources/deployments/write'
      'Microsoft.Resources/deployments/whatIf/action'
      'Microsoft.Resources/deployments/operations/read'
      'Microsoft.Resources/deployments/operationstatuses/read'
      'Microsoft.Resources/subscriptions/resourceGroups/read'
      'Microsoft.DBforPostgreSQL/flexibleServers/read'
      'Microsoft.DBforPostgreSQL/flexibleServers/start/action'
      'Microsoft.DBforPostgreSQL/flexibleServers/stop/action'
      'Microsoft.Insights/diagnosticSettings/read'
      'Microsoft.Insights/diagnosticSettings/write'
      'Microsoft.OperationalInsights/workspaces/read'
    ]
    dataActions: []
  }
  subnetJoin: {
    name: 'Noetva AZCO Hibernation Subnet Join'
    description: 'Join the container-apps subnet only (subnet scope).'
    actions: ['Microsoft.Network/virtualNetworks/subnets/read', 'Microsoft.Network/virtualNetworks/subnets/join/action']
    dataActions: []
  }
  identityAssign: {
    name: 'Noetva AZCO Hibernation Identity Assign'
    description: 'Attach one workload identity (identity scope: frontend, backend, migration only).'
    actions: ['Microsoft.ManagedIdentity/userAssignedIdentities/read', 'Microsoft.ManagedIdentity/userAssignedIdentities/assign/action']
    dataActions: []
  }
  alertWriter: {
    name: 'Noetva AZCO Hibernation Alert Toggle'
    description: 'Read and set the migration metric alert only (alert scope).'
    actions: ['Microsoft.Insights/metricAlerts/read', 'Microsoft.Insights/metricAlerts/write']
    dataActions: []
  }
  workspaceKeys: {
    name: 'Noetva AZCO Hibernation Workspace Key'
    description: 'H-15: shared-key read for the managed environment log configuration (workspace scope).'
    actions: ['Microsoft.OperationalInsights/workspaces/read', 'Microsoft.OperationalInsights/workspaces/sharedKeys/action']
    dataActions: []
  }
  registryLock: {
    name: 'Noetva AZCO Hibernation Digest Lock'
    description: 'Read and lock manifest-referenced digests (registry scope). Exact data actions UNPROVEN until I3-RT.'
    actions: ['Microsoft.ContainerRegistry/registries/read']
    dataActions: ['Microsoft.ContainerRegistry/registries/repositories/metadata/read', 'Microsoft.ContainerRegistry/registries/repositories/metadata/write']
  }
}

resource roles 'Microsoft.Authorization/roleDefinitions@2022-04-01' = [for r in items(part == 'identity' ? hibernationRoles : {}): {
  name: guid(subscription().id, 'noetva-azco-hibernation-${r.key}')
  properties: {
    roleName: r.value.name
    description: r.value.description
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: r.value.actions
        notActions: []
        dataActions: r.value.dataActions
        notDataActions: []
      }
    ]
  }
}]

// ---------------------------------------------------------------- part: environment

var p = 'noetva-${environmentName}-eus2'
var envPrincipal = part == 'environment' ? first(filter(hibernationPrincipals, h => h.env == environmentName)).principalId : ''

resource subnet 'Microsoft.Network/virtualNetworks/subnets@2023-11-01' existing = if (part == 'environment') {
  name: '${p}-vnet/snet-container-apps'
}

resource workloadIdentities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = [for n in (part == 'environment' ? ['id-frontend', 'id-backend', 'id-migration'] : []): {
  name: '${p}-${n}'
}]

resource migrationAlert 'Microsoft.Insights/metricAlerts@2018-03-01' existing = if (part == 'environment') {
  name: '${p}-alert-migration-job-failed'
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = if (part == 'environment') {
  name: '${p}-log'
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = if (part == 'environment') {
  name: replace('${p}acr', '-', '')
}

resource rgOperator 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (part == 'environment') {
  name: guid(resourceGroup().id, envPrincipal, roleIds.?operator ?? '')
  properties: { roleDefinitionId: roleIds.?operator ?? '', principalId: envPrincipal, principalType: 'ServicePrincipal' }
}

resource subnetJoin 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (part == 'environment') {
  scope: subnet
  name: guid(subnet.id, envPrincipal, roleIds.?subnetJoin ?? '')
  properties: { roleDefinitionId: roleIds.?subnetJoin ?? '', principalId: envPrincipal, principalType: 'ServicePrincipal' }
}

resource identityAssign 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (n, i) in (part == 'environment' ? ['id-frontend', 'id-backend', 'id-migration'] : []): {
  scope: workloadIdentities[i]
  name: guid(workloadIdentities[i].id, envPrincipal, roleIds.?identityAssign ?? '')
  properties: { roleDefinitionId: roleIds.?identityAssign ?? '', principalId: envPrincipal, principalType: 'ServicePrincipal' }
}]

resource alertToggle 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (part == 'environment') {
  scope: migrationAlert
  name: guid(migrationAlert.id, envPrincipal, roleIds.?alertWriter ?? '')
  properties: { roleDefinitionId: roleIds.?alertWriter ?? '', principalId: envPrincipal, principalType: 'ServicePrincipal' }
}

resource workspaceKey 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (part == 'environment') {
  scope: workspace
  name: guid(workspace.id, envPrincipal, roleIds.?workspaceKeys ?? '')
  properties: { roleDefinitionId: roleIds.?workspaceKeys ?? '', principalId: envPrincipal, principalType: 'ServicePrincipal' }
}

resource registryLock 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (part == 'environment') {
  scope: registry
  name: guid(registry.id, envPrincipal, roleIds.?registryLock ?? '')
  properties: { roleDefinitionId: roleIds.?registryLock ?? '', principalId: envPrincipal, principalType: 'ServicePrincipal' }
}

// ---------------------------------------------------------------- part: storage

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' existing = if (part == 'storage') {
  name: storageAccountName
}

resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' existing = if (part == 'storage') {
  parent: storageAccount
  name: 'default'
}

resource stateTables 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' existing = [for h in (part == 'storage' ? hibernationPrincipals : []): {
  parent: tableService
  name: 'noetvalifecycle${h.env}'
}]

resource hibernationOwnershipTables 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' existing = [for h in (part == 'storage' ? hibernationPrincipals : []): {
  parent: tableService
  name: 'noetvaownership${h.env}'
}]

// STATE table: READ only (the protected row is written by id-lifecycle alone).
resource hibernationStateReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (h, i) in (part == 'storage' ? hibernationPrincipals : []): {
  scope: stateTables[i]
  name: guid(stateTables[i].id, h.principalId, tableReaderRoleId)
  properties: { roleDefinitionId: tableReaderRoleId, principalId: h.principalId, principalType: 'ServicePrincipal' }
}]

// OWNERSHIP table: coordination writer (mutate_with_ownership renews, intents, outcomes).
resource hibernationOwnershipWriter 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (h, i) in (part == 'storage' ? hibernationPrincipals : []): {
  scope: hibernationOwnershipTables[i]
  name: guid(hibernationOwnershipTables[i].id, h.principalId, tableWriterRoleId)
  properties: { roleDefinitionId: tableWriterRoleId, principalId: h.principalId, principalType: 'ServicePrincipal' }
}]

output environmentsValidated bool = assertOnlyDevDemo
output principalIds array = [for (env, i) in (part == 'identity' ? environments : []): idHibernation[i].properties.principalId]
output clientIds array = [for (env, i) in (part == 'identity' ? environments : []): idHibernation[i].properties.clientId]
// Deterministic role definition IDs (the names above); consumed by part=environment.
output roleIds object = toObject(items(hibernationRoles), r => r.key, r => subscriptionResourceId('Microsoft.Authorization/roleDefinitions', guid(subscription().id, 'noetva-azco-hibernation-${r.key}')))
