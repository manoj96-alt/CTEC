// Per-environment, non-destructive lifecycle identities and the AZCO custom
// roles (CDD-095 sections 10.2-10.3; H-17, A-02/A-03). Deployed into
// rg-noetva-lifecycle. For EACH environment in `environments` (dev, demo):
//   id-lifecycle-<env>    start/stop/read + its own table (via storage module)
// federated ONLY to its lifecycle workflow files on refs/heads/main under the
// immutable repository subject (CDD-096 s.7.3). The verification
// executor identities live in verify-exec-identity.bicep. No wildcard,
// no prod, no staging. No custom role here contains any delete, any
// Microsoft.Authorization WRITE action, listkeys, listSecrets or jobs/write.
// AZCO-I3 (CDD-097 s.14): the operator role gains exactly three READ actions so
// the Resume access checkpoint can machine-verify role assignments (s.10.2).
// E97-2 s.4.2/s.4.9: plus the read-only inventory operations P-1, P-5, P-6 on that
// role, and four single-action inventory roles (P-2, P-3, P-4, P-7) assigned only at
// their exact resource scopes by lifecycle-inventory-access.bicep.
metadata description = 'AZCO per-environment lifecycle identities and least-privilege custom roles'

param namePrefix string
param location string
param tags object
param githubRepository string

@description('Immutable GitHub OIDC subject prefix, repo:<owner>@<owner-id>/<repo>@<repo-id> (CDD-096 s.7.1)')
param githubOidcSubjectPrefix string

@description('Lifecycle-managed environments to provision (subset of dev, demo).')
param environments array

var invalid = filter(environments, e => !contains(['dev', 'demo'], e))
var assertOnlyDevDemo = empty(invalid) ? true : fail('only dev and demo are within AZCO authority')

resource idLifecycle 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for env in environments: {
  name: '${namePrefix}-id-lifecycle-${env}'
  location: location
  tags: tags
}]

// Workflow files whose jobs may act as id-lifecycle-<env> (CDD-096 s.7.3).
var lifecycleWorkflowFiles = [
  'azure-lifecycle-start.yml'
  'azure-lifecycle-attest.yml'
  'azure-lifecycle-stop.yml'
  'azure-lifecycle-status.yml'
  'azure-lifecycle-extend.yml'
  'azure-lifecycle-hold.yml'
  'azure-lifecycle-nightly-sweep.yml'
  'azure-lifecycle-restart-monitor.yml'
  'azure-lifecycle-reconcile.yml'
  // AZCO-I3 (CDD-097 s.15.1): state writes of Hibernate/Resume and the DNS gate.
  'azure-lifecycle-hibernate.yml'
  'azure-lifecycle-resume.yml'
  'azure-lifecycle-dns-gate.yml'
]
// One credential per (environment, workflow); no name-based subject (CDD-096 s.7).
var idLifecycleCredentials = flatten(map(range(0, length(environments)), i => map(lifecycleWorkflowFiles, wf => {
  index: i
  env: environments[i]
  workflow: wf
})))

@batchSize(1)
resource idLifecycleFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = [for c in idLifecycleCredentials: {
  parent: idLifecycle[c.index]
  name: 'gh-${c.env}-${replace(c.workflow, '.yml', '')}'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: '${githubOidcSubjectPrefix}:environment:${c.env}:job_workflow_ref:${githubRepository}/.github/workflows/${c.workflow}@refs/heads/main'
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
          // CDD-097 s.14 (read-only; role-assignment WRITE stays impossible):
          'Microsoft.Authorization/roleAssignments/read'
          'Microsoft.Authorization/roleDefinitions/read'
          'Microsoft.ManagedIdentity/userAssignedIdentities/read'
          // CDD-097 E97-2 s.4.2 P-1, P-5, P-6 (read-only; this role is assigned at rg-noetva-<env>):
          'Microsoft.Resources/subscriptions/resourceGroups/resources/read'
          'Microsoft.Consumption/budgets/read'
          'Microsoft.Authorization/policyAssignments/read'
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

// CDD-096 s.9.1: read-only access to the PROTECTED state table for the
// verification executor and the CI/CD identity (no write, no delete).
resource tableReaderRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(subscription().id, 'noetva-azco-lifecycle-table-reader')
  properties: {
    roleName: 'Noetva AZCO Lifecycle Table Reader'
    description: 'Read lifecycle rows in ONE table. No write, no delete.'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: []
        notActions: []
        dataActions: [
          'Microsoft.Storage/storageAccounts/tableServices/tables/entities/read'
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

// ---- E97-2 s.4.2: single-action inventory roles (read-only; exact resource scopes) ----
// Each is assigned ONLY at the one resource named in its description, by
// lifecycle-inventory-access.bicep. No data action anywhere (S-KV-1): a secret VALUE
// needs Microsoft.KeyVault/vaults/secrets/getSecret/action, which no AZCO role holds.
var inventoryRoles = {
  subnetReader: {
    key: 'noetva-azco-inventory-subnet-reader'
    roleName: 'Noetva AZCO Inventory Subnet Reader'
    description: 'E97-2 P-2: read the snet-postgres subnet definition. Assigned only at that subnet.'
    action: 'Microsoft.Network/virtualNetworks/subnets/read'
  }
  dnsLinkReader: {
    key: 'noetva-azco-inventory-dns-link-reader'
    roleName: 'Noetva AZCO Inventory DNS Link Reader'
    description: 'E97-2 P-3: read the PostgreSQL private DNS zone virtual-network link. Assigned only at that link (fallback: its zone).'
    action: 'Microsoft.Network/privateDnsZones/virtualNetworkLinks/read'
  }
  secretMetadataReader: {
    key: 'noetva-azco-inventory-secret-metadata-reader'
    roleName: 'Noetva AZCO Inventory Secret Metadata Reader'
    description: 'E97-2 P-4: view secret properties, never values (control plane). Assigned only at the environment Key Vault.'
    action: 'Microsoft.KeyVault/vaults/secrets/read'
  }
  pgConfigReader: {
    key: 'noetva-azco-inventory-pg-config-reader'
    roleName: 'Noetva AZCO Inventory PostgreSQL Configuration Reader'
    description: 'E97-2 P-7: read PostgreSQL server parameters. Assigned only at the environment PostgreSQL server.'
    action: 'Microsoft.DBforPostgreSQL/flexibleServers/configurations/read'
  }
}

resource inventoryRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = [for r in items(inventoryRoles): {
  name: guid(subscription().id, r.value.key)
  properties: {
    roleName: r.value.roleName
    description: r.value.description
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: [r.value.action]
        notActions: []
        dataActions: []
        notDataActions: []
      }
    ]
  }
}]

output environmentsValidated bool = assertOnlyDevDemo
output lifecyclePrincipalIds array = [for (env, i) in environments: idLifecycle[i].properties.principalId]
output lifecycleClientIds array = [for (env, i) in environments: idLifecycle[i].properties.clientId]
output lifecycleOperatorRoleId string = lifecycleOperatorRole.id
output verifyExecutorReaderRoleId string = verifyExecutorReaderRole.id
output verifyExecutorRoleId string = verifyExecutorRole.id
output tableWriterRoleId string = tableWriterRole.id
output tableReaderRoleId string = tableReaderRole.id
output evidenceReaderRoleId string = evidenceReaderRole.id
output evidenceCreatorRoleId string = evidenceCreatorRole.id
// E97-2 s.4.9: role IDs for lifecycle-inventory-access.bicep (items() is key-sorted:
// dnsLinkReader, pgConfigReader, secretMetadataReader, subnetReader).
output inventoryRoleIds object = toObject(items(inventoryRoles), r => r.key, r => subscriptionResourceId('Microsoft.Authorization/roleDefinitions', guid(subscription().id, r.value.key)))
