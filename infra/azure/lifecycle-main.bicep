// AZCO lifecycle control plane (CDD-095 AZCO-I1; deployed at I1-RT RT-2 under
// a separate CP authorization -- never by this source change). Subscription
// scope, additive: it does not modify main.bicep/resources.bicep resources.
//
// For each environment in `environments` (default: dev ONLY; demo requires its
// own later authorization; staging/prod are rejected):
//   * id-lifecycle-<env>, id-verify-exec-<env> (rg-noetva-lifecycle) and
//     id-dbverify-<env> (environment RG), each federated/assigned per env;
//   * tables noetvalifecycle<env> (protected state) and noetvaownership<env>
//     (coordination; CDD-096 s.9) and container verify-evidence-<env> with
//     exact-object RBAC (B-02);
//   * heartbeat DCR + alerts (s.16);
//   * AZCO-I3 (CDD-097 s.14/s.15.1): id-hibernation-<env> with its exact-scope grants
//     and the immutable manifests-<env> container (deployed at I3-RT CP only);
//   * E97-2 s.4.9: id-lifecycle-<env> exact-scope inventory reads (P-2/P-3/P-4/P-7).
// The verify-job Deny policy (verify-job-policy.bicep, RT-5a) and the job
// itself (db-verify-deploy.bicep, RT-5b) are deployed separately because they
// pin the verify image digest, which exists only after the image push.
targetScope = 'subscription'

metadata description = 'AZCO lifecycle control plane -- per-environment state, identities, evidence and heartbeat'

param location string = 'eastus2'
param namePrefix string = 'noetva-lifecycle-eus2'
param githubRepository string

@description('Immutable GitHub OIDC subject prefix of this repository (CDD-096 s.7.1). Public metadata, not a secret.')
param githubOidcSubjectPrefix string = 'repo:manoj96-alt@65677204/CTEC@1325924161'

@description('Lifecycle-managed environments to provision. Subset of dev, demo. Dev-only at I1-RT.')
param environments array = ['dev']

@description('Operator alert recipient (OPERATIONALLY-SENSITIVE; supplied at deploy time)')
param alertEmail string

var invalid = filter(environments, e => !contains(['dev', 'demo'], e))
var assertOnlyDevDemo = empty(invalid) ? true : fail('only dev and demo are within AZCO authority')

var tags = {
  environment: 'lifecycle'
  application: 'noetva'
  'managed-by': 'bicep'
  purpose: 'azco-lifecycle-control-plane'
  'customer-facing': 'false'
}

resource rg 'Microsoft.Resources/resourceGroups@2023-07-01' = {
  name: 'rg-noetva-lifecycle'
  location: location
  tags: tags
}

module identity 'modules/lifecycle-identity.bicep' = {
  name: 'azco-lifecycle-identity'
  scope: rg
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    githubRepository: githubRepository
    githubOidcSubjectPrefix: githubOidcSubjectPrefix
    environments: environments
  }
}

module verifyExec 'modules/verify-exec-identity.bicep' = {
  name: 'azco-verify-exec-identity'
  scope: rg
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    githubRepository: githubRepository
    githubOidcSubjectPrefix: githubOidcSubjectPrefix
    environments: environments
  }
}

module dbverify 'modules/dbverify-identity.bicep' = [for env in environments: {
  name: 'azco-dbverify-identity-${env}'
  scope: resourceGroup('rg-noetva-${env}')
  params: {
    namePrefix: 'noetva-${env}-eus2'
    location: location
    tags: union(tags, { environment: env })
    acrName: 'noetva${env}eus2acr'
  }
}]

resource cicd 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = [for env in environments: {
  scope: resourceGroup('rg-noetva-${env}')
  name: 'noetva-${env}-eus2-id-cicd'
}]

module heartbeat 'modules/lifecycle-heartbeat.bicep' = {
  name: 'azco-lifecycle-heartbeat'
  scope: rg
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    alertEmail: alertEmail
    environmentWriters: [for (env, i) in environments: {
      env: env
      lifecyclePrincipalId: identity.outputs.lifecyclePrincipalIds[i]
    }]
  }
}

module storage 'modules/lifecycle-state-storage.bicep' = {
  name: 'azco-lifecycle-state-storage'
  scope: rg
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    logAnalyticsWorkspaceId: heartbeat.outputs.workspaceId
    tableWriterRoleId: identity.outputs.tableWriterRoleId
    tableReaderRoleId: identity.outputs.tableReaderRoleId
    evidenceReaderRoleId: identity.outputs.evidenceReaderRoleId
    evidenceCreatorRoleId: identity.outputs.evidenceCreatorRoleId
    environmentPrincipals: [for (env, i) in environments: {
      env: env
      lifecyclePrincipalId: identity.outputs.lifecyclePrincipalIds[i]
      verifyExecPrincipalId: verifyExec.outputs.principalIds[i]
      cicdPrincipalId: cicd[i].properties.principalId
      dbverifyPrincipalId: dbverify[i].outputs.principalId
    }]
  }
}

// ---- AZCO-I3: hibernation identity and manifest storage (CDD-097 s.14) -------------
module hibernation 'modules/hibernation-identity.bicep' = {
  name: 'azco-hibernation-identity'
  scope: rg
  params: {
    part: 'identity'
    namePrefix: namePrefix
    location: location
    tags: tags
    githubRepository: githubRepository
    githubOidcSubjectPrefix: githubOidcSubjectPrefix
    environments: environments
  }
}

module hibernationEnvironment 'modules/hibernation-identity.bicep' = [for (env, i) in environments: {
  name: 'azco-hibernation-environment-${env}'
  scope: resourceGroup('rg-noetva-${env}')
  params: {
    part: 'environment'
    environmentName: env
    hibernationPrincipals: [{ env: env, principalId: hibernation.outputs.principalIds[i] }]
    roleIds: hibernation.outputs.roleIds
  }
}]

module hibernationStorage 'modules/hibernation-identity.bicep' = {
  name: 'azco-hibernation-storage'
  scope: rg
  params: {
    part: 'storage'
    storageAccountName: storage.outputs.storageAccountName
    tableWriterRoleId: identity.outputs.tableWriterRoleId
    tableReaderRoleId: identity.outputs.tableReaderRoleId
    hibernationPrincipals: [for (env, i) in environments: { env: env, principalId: hibernation.outputs.principalIds[i] }]
  }
}

module manifests 'modules/manifest-storage.bicep' = {
  name: 'azco-manifest-storage'
  scope: rg
  params: {
    storageAccountName: storage.outputs.storageAccountName
    evidenceReaderRoleId: identity.outputs.evidenceReaderRoleId
    evidenceCreatorRoleId: identity.outputs.evidenceCreatorRoleId
    environmentPrincipals: [for (env, i) in environments: {
      env: env
      lifecyclePrincipalId: identity.outputs.lifecyclePrincipalIds[i]
      hibernationPrincipalId: hibernation.outputs.principalIds[i]
    }]
  }
}

// Control-plane roles at each environment RG only -- never subscription-wide.
module lifecycleOperator 'modules/lifecycle-role-assignment.bicep' = [for (env, i) in environments: {
  name: 'azco-lifecycle-operator-${env}'
  scope: resourceGroup('rg-noetva-${env}')
  params: {
    principalId: identity.outputs.lifecyclePrincipalIds[i]
    roleDefinitionId: identity.outputs.lifecycleOperatorRoleId
  }
}]

module verifyExecReader 'modules/lifecycle-role-assignment.bicep' = [for (env, i) in environments: {
  name: 'azco-verify-exec-reader-${env}'
  scope: resourceGroup('rg-noetva-${env}')
  params: {
    principalId: verifyExec.outputs.principalIds[i]
    roleDefinitionId: identity.outputs.verifyExecutorReaderRoleId
  }
}]

// CDD-097 E97-2 s.4.9: id-lifecycle-<env> inventory reads at exact resource scopes
// (P-2 snet-postgres, P-3 PostgreSQL DNS link, P-4 Key Vault secret metadata, P-7
// PostgreSQL configurations). P-1/P-5/P-6 ride on lifecycleOperator above.
module inventoryAccess 'modules/lifecycle-inventory-access.bicep' = [for (env, i) in environments: {
  name: 'azco-lifecycle-inventory-${env}'
  scope: resourceGroup('rg-noetva-${env}')
  params: {
    environmentName: env
    lifecyclePrincipalId: identity.outputs.lifecyclePrincipalIds[i]
    inventoryRoleIds: identity.outputs.inventoryRoleIds
  }
}]

output environmentsValidated bool = assertOnlyDevDemo
output storageAccountName string = storage.outputs.storageAccountName
output verifyExecutorRoleId string = identity.outputs.verifyExecutorRoleId
// Client IDs and ingest URLs are OPERATIONALLY-SENSITIVE: the operator stores
// them as GitHub environment SECRETS (RT-6); they are never committed.
output lifecycleClientIds array = identity.outputs.lifecycleClientIds
output verifyExecClientIds array = verifyExec.outputs.clientIds
output verifyExecPrincipalIds array = verifyExec.outputs.principalIds
output heartbeatIngestUrls array = heartbeat.outputs.ingestUrls
// OPERATIONALLY-SENSITIVE: stored as the GitHub environment SECRET NOETVA_HIBERNATION_CLIENT_ID (I3-RT GH).
output hibernationClientIds array = hibernation.outputs.clientIds
