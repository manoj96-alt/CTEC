// CDD-096 s.6 -- least-privilege CI/CD authorization (P-1).
// Subscription scope: the Noetva CI/CD custom role definitions (assignable
// ONLY within rg-noetva-dev / rg-noetva-demo) and, per environment, the
// resource-scoped assignments for noetva-<env>-eus2-id-cicd
// (modules/cicd-authorization.bicep).
//
// Explicit allow-lists only: no wildcard, no notActions, no Microsoft.Authorization,
// ManagedIdentity write, Key Vault, PostgreSQL, Network, Insights or
// Deployments action. The conditional grants C-1..C-3 default to false and are
// enabled only on the Dev-proven evidence required by CDD-096 s.6; Demo then
// receives exactly the Dev-proven set. Deployed only by an operator under the
// separately authorized runtime steps RT-P1-1/5/9 (CDD-096 s.17), Dev first.
targetScope = 'subscription'

metadata description = 'Noetva CI/CD least-privilege role definitions and resource-scoped assignments (CDD-096)'

@description('Environments to authorize in this deployment (Dev first, then Demo; CDD-096 s.17).')
param environments array = ['dev']

@description('C-1: Microsoft.App/managedEnvironments/join/action on the environment CAE (only if proven necessary by P7).')
param enableManagedEnvironmentJoin bool = false

@description('C-2: userAssignedIdentities/assign/action on exactly id-backend, id-frontend, id-migration (only if proven necessary by P7).')
param enableApplicationIdentityAssign bool = false

@description('C-3: listSecrets on exactly the backend app and the migrate job (Key Vault references only; only if proven necessary by P7).')
param enableSecretReferenceRead bool = false

var invalid = filter(environments, e => !contains(['dev', 'demo'], e))
var assertOnlyDevDemo = empty(invalid) ? true : fail('CDD-096 authorizes CI/CD roles only for dev and demo')

var assignableScopes = [
  '${subscription().id}/resourceGroups/rg-noetva-dev'
  '${subscription().id}/resourceGroups/rg-noetva-demo'
]

var roles = {
  reader: {
    name: 'Noetva CICD Reader'
    description: 'CDD-096 R-READ: read the environment resource group, apps, jobs, executions, CAE and registry. No write.'
    actions: [
      'Microsoft.Resources/subscriptions/resourceGroups/read'
      'Microsoft.App/containerApps/read'
      'Microsoft.App/containerApps/revisions/read'
      'Microsoft.App/jobs/read'
      'Microsoft.App/jobs/executions/read'
      'Microsoft.App/managedEnvironments/read'
      'Microsoft.ContainerRegistry/registries/read'
    ]
  }
  appDeployer: {
    name: 'Noetva CICD App Deployer'
    description: 'CDD-096 R-APP: update one container app (assigned at the app resource only).'
    actions: [
      'Microsoft.App/containerApps/write'
    ]
  }
  jobRunner: {
    name: 'Noetva CICD Job Runner'
    description: 'CDD-096 R-JOB: update and start one job (assigned at the migrate job resource only).'
    actions: [
      'Microsoft.App/jobs/write'
      'Microsoft.App/jobs/start/action'
    ]
  }
  jobStarter: {
    name: 'Noetva CICD Job Starter'
    description: 'CDD-096 R-START: start one job (assigned at the demo golden-restore job resource only).'
    actions: [
      'Microsoft.App/jobs/start/action'
    ]
  }
  environmentJoin: {
    name: 'Noetva CICD Environment Join'
    description: 'CDD-096 C-1 R-JOIN: join the environment CAE (linked check on app/job update).'
    actions: [
      'Microsoft.App/managedEnvironments/join/action'
    ]
  }
  identityAssign: {
    name: 'Noetva CICD Identity Assign'
    description: 'CDD-096 C-2 R-ASSIGN: assign one application identity (assigned at id-backend, id-frontend, id-migration only).'
    actions: [
      'Microsoft.ManagedIdentity/userAssignedIdentities/assign/action'
    ]
  }
  secretReferenceRead: {
    name: 'Noetva CICD Secret Reference Read'
    description: 'CDD-096 C-3 R-SECREF: list Key Vault secret REFERENCES of the backend app or migrate job (never db-bootstrap).'
    actions: [
      'Microsoft.App/containerApps/listSecrets/action'
      'Microsoft.App/jobs/listSecrets/action'
    ]
  }
}

resource roleDefinitions 'Microsoft.Authorization/roleDefinitions@2022-04-01' = [for r in items(roles): {
  name: guid(subscription().id, 'noetva-cicd-${r.key}')
  properties: {
    roleName: r.value.name
    description: r.value.description
    type: 'CustomRole'
    assignableScopes: assignableScopes
    permissions: [
      {
        actions: r.value.actions
        notActions: []
        dataActions: []
        notDataActions: []
      }
    ]
  }
}]

// Deterministic role-definition IDs (same guid() as the definition names above).
var roleIds = toObject(items(roles), r => r.key, r => subscriptionResourceId('Microsoft.Authorization/roleDefinitions', guid(subscription().id, 'noetva-cicd-${r.key}')))

module environmentAuthorization 'modules/cicd-authorization.bicep' = [for env in environments: {
  name: 'cicd-authorization-${env}'
  scope: resourceGroup('rg-noetva-${env}')
  dependsOn: [roleDefinitions]
  params: {
    environmentName: env
    readerRoleId: roleIds.reader
    appDeployerRoleId: roleIds.appDeployer
    jobRunnerRoleId: roleIds.jobRunner
    jobStarterRoleId: roleIds.jobStarter
    environmentJoinRoleId: roleIds.environmentJoin
    identityAssignRoleId: roleIds.identityAssign
    referenceReadRoleId: roleIds.secretReferenceRead
    enableManagedEnvironmentJoin: enableManagedEnvironmentJoin
    enableApplicationIdentityAssign: enableApplicationIdentityAssign
    enableSecretReferenceRead: enableSecretReferenceRead
  }
}]

output environmentsValidated bool = assertOnlyDevDemo
output roleDefinitionIds object = roleIds
