// Verification-executor identities (CDD-095 G-5, A-03, section 13.5). One
// per environment, federated ONLY to `repo:<repo>:environment:<env>`. Its
// sole start authority -- the 'Noetva AZCO Verify Executor' role -- is
// assigned at the db-verify JOB'S RESOURCE SCOPE by db-verify-deploy.bicep,
// so it structurally cannot start the migration, bootstrap or golden-restore
// jobs. Read access is the separate 'Verify Executor Reader' role at the
// environment resource group (assigned by lifecycle-main.bicep).
metadata description = 'AZCO per-environment verification executor identities'

param namePrefix string
param location string
param tags object
param githubRepository string

@description('Lifecycle-managed environments (subset of dev, demo).')
param environments array

var invalid = filter(environments, e => !contains(['dev', 'demo'], e))
var assertOnlyDevDemo = empty(invalid) ? true : fail('only dev and demo are within AZCO authority')

resource idVerifyExec 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for env in environments: {
  name: '${namePrefix}-id-verify-exec-${env}'
  location: location
  tags: tags
}]

resource federation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = [for (env, i) in environments: {
  parent: idVerifyExec[i]
  name: 'github-${env}'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: 'repo:${githubRepository}:environment:${env}'
    audiences: ['api://AzureADTokenExchange']
  }
}]

output environmentsValidated bool = assertOnlyDevDemo
output principalIds array = [for (env, i) in environments: idVerifyExec[i].properties.principalId]
output clientIds array = [for (env, i) in environments: idVerifyExec[i].properties.clientId]
