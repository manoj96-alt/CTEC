// RT-5 (AZ-ND-DEP) composition root, deployed at the ENVIRONMENT resource group
// by the operator under a separate authorization, AFTER: the lifecycle plane
// (lifecycle-main.bicep, RT-2), the two Key Vault secrets (SECRET, RT-3), the
// noetva_verify database role (DB, RT-4) and the verify image push. It
// deploys ONLY the db-verify job into the EXISTING managed environment plus
// three role assignments; no other resource is created or changed. The
// verify-job policy (E1) is already assigned, so a non-compliant definition
// is denied at this deployment.
targetScope = 'resourceGroup'

metadata description = 'AZCO db-verify job and its exact-scope role assignments (one environment)'

@allowed(['dev', 'demo'])
param environmentName string
param location string = 'eastus2'
param namePrefix string = 'noetva-${environmentName}-eus2'

@description('Digest-pinned verify image in this environment\'s ACR')
param verifyImageReference string

@description('Storage account (rg-noetva-lifecycle) holding verify-evidence-<env>')
param evidenceStorageAccountName string

@description('Principal ID of id-verify-exec-<env>')
param verifyExecPrincipalId string

@description('Resource ID of the Noetva AZCO Verify Executor role')
param verifyExecutorRoleId string

var keyVaultSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'
var tags = {
  environment: environmentName
  application: 'noetva'
  'managed-by': 'bicep'
  purpose: 'azco-db-verify'
}

resource cae 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: '${namePrefix}-cae'
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: replace('${namePrefix}acr', '-', '')
}

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: '${namePrefix}-kv'
}

resource verifyDsnSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: kv
  name: 'ctec-verify-database-url'
}

resource fingerprintKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: kv
  name: 'ctec-verify-fingerprint-key'
}

resource idDbVerify 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: '${namePrefix}-id-dbverify'
}

module job 'modules/container-apps-job-db-verify.bicep' = {
  name: 'db-verify-job'
  params: {
    name: '${namePrefix}-db-verify'
    location: location
    tags: tags
    environmentId: cae.id
    imageReference: verifyImageReference
    identityId: idDbVerify.id
    identityClientId: idDbVerify.properties.clientId
    acrLoginServer: acr.properties.loginServer
    verifyDsnSecretUrl: verifyDsnSecret.properties.secretUri
    fingerprintKeySecretUrl: fingerprintKeySecret.properties.secretUri
    evidenceAccountUrl: 'https://${evidenceStorageAccountName}.blob.${environment().suffixes.storage}'
    evidenceContainer: 'verify-evidence-${environmentName}'
  }
}

resource deployedJob 'Microsoft.App/jobs@2024-03-01' existing = {
  name: '${namePrefix}-db-verify'
  dependsOn: [job]
}

// The ONLY start authority of the executor: this one job's resource scope.
resource executorAtJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: deployedJob
  name: guid(deployedJob.id, verifyExecPrincipalId, verifyExecutorRoleId)
  properties: { roleDefinitionId: verifyExecutorRoleId, principalId: verifyExecPrincipalId, principalType: 'ServicePrincipal' }
}

// Secret-scope reads for exactly the two verification secrets (E6).
resource dsnReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: verifyDsnSecret
  name: guid(verifyDsnSecret.id, idDbVerify.id, keyVaultSecretsUserRoleId)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRoleId)
    principalId: idDbVerify.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource keyReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: fingerprintKeySecret
  name: guid(fingerprintKeySecret.id, idDbVerify.id, keyVaultSecretsUserRoleId)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRoleId)
    principalId: idDbVerify.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

output jobName string = job.outputs.jobName
