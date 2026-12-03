// Per-environment, non-destructive lifecycle identities and the AZCO custom
// roles (CDD-095 sections 10.2-10.3; H-17, A-02/A-03). Deployed into
// rg-noetva-lifecycle. For EACH environment in `environments` (dev, demo):
//   id-lifecycle-<env>    start/stop/read + its own table (via storage module)
// federated ONLY to `repo:<repo>:environment:<env>`. The verification
// executor identities live in verify-exec-identity.bicep. No wildcard,
// no prod, no staging. No custom role here contains any delete, any
// Microsoft.Authorization action, listkeys, listSecrets or jobs/write.
metadata description = 'AZCO per-environment lifecycle identities and least-privilege custom roles'

param namePrefix string
param location string
param tags object
param githubRepository string

@description('Lifecycle-managed environments to provision (subset of dev, demo).')
param environments array

var invalid = filter(environments, e => !contains(['dev', 'demo'], e))
var assertOnlyDevDemo = empty(invalid) ? true : fail('only dev and demo are within AZCO authority')

resource idLifecycle 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for env in environments: {
  name: '${namePrefix}-id-lifecycle-${env}'
  location: location
  tags: tags
}]

resource lifecycleFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = [for (env, i) in environments: {
  parent: idLifecycle[i]
  name: 'github-${env}'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: 'repo:${githubRepository}:environment:${env}'
    audiences: ['api://AzureADTokenExchange']
  }
}]

// ---- custom roles (assignable within this subscription only) --------------

resource lifecycleOperatorRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(subscription().id, 'noetva-azco-lifecycle-operator')
  properties: {
    roleName: 'Noetva AZCO Lifecycle Operator'
    description: 'Non-destructive lifecycle control of one environment: app start/stop, PostgreSQL start/stop, read-only inspection. No delete, no write, no secrets.'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: [
          'Microsoft.App/containerApps/read'
          'Microsoft.App/containerApps/start/action'
          'Microsoft.App/containerApps/stop/action'
          'Microsoft.App/containerApps/revisions/read'
          'Microsoft.App/jobs/read'
          'Microsoft.App/jobs/executions/read'
          'Microsoft.App/managedEnvironments/read'
          'Microsoft.DBforPostgreSQL/flexibleServers/read'
          'Microsoft.DBforPostgreSQL/flexibleServers/start/action'
          'Microsoft.DBforPostgreSQL/flexibleServers/stop/action'
          'Microsoft.Insights/eventtypes/values/read'
          'Microsoft.Resources/subscriptions/resourceGroups/read'
        ]
        notActions: []
        dataActions: []
        notDataActions: []
      }
    ]
  }
}

resource verifyExecutorReaderRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(subscription().id, 'noetva-azco-verify-executor-reader')
  properties: {
    roleName: 'Noetva AZCO Verify Executor Reader'
    description: 'Read-only facts the verification executor needs (job definition/executions, activity log for the start caller).'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: [
          'Microsoft.App/containerApps/read'
          'Microsoft.App/jobs/read'
          'Microsoft.App/jobs/executions/read'
          'Microsoft.DBforPostgreSQL/flexibleServers/read'
          'Microsoft.Insights/eventtypes/values/read'
          'Microsoft.Resources/subscriptions/resourceGroups/read'
        ]
        notActions: []
        dataActions: []
        notDataActions: []
      }
    ]
  }
}

resource verifyExecutorRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(subscription().id, 'noetva-azco-verify-executor')
  properties: {
    roleName: 'Noetva AZCO Verify Executor'
    description: 'Start the read-only db-verify job. Assigned ONLY at that job\'s resource scope.'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: [
          'Microsoft.App/jobs/read'
          'Microsoft.App/jobs/start/action'
          'Microsoft.App/jobs/executions/read'
        ]
        notActions: []
        dataActions: []
        notDataActions: []
      }
    ]
  }
}

resource tableWriterRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(subscription().id, 'noetva-azco-lifecycle-table-writer')
  properties: {
    roleName: 'Noetva AZCO Lifecycle Table Writer'
    description: 'Read/insert/replace lifecycle rows in ONE table. No delete.'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: []
        notActions: []
        dataActions: [
          'Microsoft.Storage/storageAccounts/tableServices/tables/entities/read'
          'Microsoft.Storage/storageAccounts/tableServices/tables/entities/write'
          'Microsoft.Storage/storageAccounts/tableServices/tables/entities/add/action'
          'Microsoft.Storage/storageAccounts/tableServices/tables/entities/update/action'
        ]
        notDataActions: []
      }
    ]
  }
}

resource evidenceReaderRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(subscription().id, 'noetva-azco-evidence-reader')
  properties: {
    roleName: 'Noetva AZCO Evidence Reader'
    description: 'Read blobs in ONE evidence container.'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: []
        notActions: []
        dataActions: ['Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read']
        notDataActions: []
      }
    ]
  }
}

resource evidenceCreatorRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(subscription().id, 'noetva-azco-evidence-creator')
  properties: {
    roleName: 'Noetva AZCO Evidence Creator'
    description: 'Create blobs in ONE evidence container. No read of other data, no delete.'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: []
        notActions: []
        dataActions: [
          'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/write'
          'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/add/action'
        ]
        notDataActions: []
      }
    ]
  }
}

output environmentsValidated bool = assertOnlyDevDemo
output lifecyclePrincipalIds array = [for (env, i) in environments: idLifecycle[i].properties.principalId]
output lifecycleClientIds array = [for (env, i) in environments: idLifecycle[i].properties.clientId]
output lifecycleOperatorRoleId string = lifecycleOperatorRole.id
output verifyExecutorReaderRoleId string = verifyExecutorReaderRole.id
output verifyExecutorRoleId string = verifyExecutorRole.id
output tableWriterRoleId string = tableWriterRole.id
output evidenceReaderRoleId string = evidenceReaderRole.id
output evidenceCreatorRoleId string = evidenceCreatorRole.id
