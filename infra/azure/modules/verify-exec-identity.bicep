// Verification-executor identities (CDD-095 G-5, A-03, section 13.5). One
// per environment, federated ONLY to the start/stop/reconcile workflow files
// on refs/heads/main under the immutable repository subject (CDD-096 s.7.3). Its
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

@description('Immutable GitHub OIDC subject prefix, repo:<owner>@<owner-id>/<repo>@<repo-id> (CDD-096 s.7.1)')
param githubOidcSubjectPrefix string

@description('Lifecycle-managed environments (subset of dev, demo).')
param environments array

var invalid = filter(environments, e => !contains(['dev', 'demo'], e))
var assertOnlyDevDemo = empty(invalid) ? true : fail('only dev and demo are within AZCO authority')

resource idVerifyExec 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for env in environments: {
  name: '${namePrefix}-id-verify-exec-${env}'
  location: location
  tags: tags
}]

// Workflow files whose jobs may act as id-verify-exec-<env> (CDD-096 s.7.3).
var verifyWorkflowFiles = [
  'azure-lifecycle-start.yml'
  'azure-lifecycle-stop.yml'
  'azure-lifecycle-reconcile.yml'
  'azure-lifecycle-resume.yml'
]
// One credential per (environment, workflow); no name-based subject (CDD-096 s.7).
var idVerifyExecCredentials = flatten(map(range(0, length(environments)), i => map(verifyWorkflowFiles, wf => {
  index: i
  env: environments[i]
  workflow: wf
})))

@batchSize(1)
resource idVerifyExecFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = [for c in idVerifyExecCredentials: {
  parent: idVerifyExec[c.index]
  name: 'gh-${c.env}-${replace(c.workflow, '.yml', '')}'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: '${githubOidcSubjectPrefix}:environment:${c.env}:job_workflow_ref:${githubRepository}/.github/workflows/${c.workflow}@refs/heads/main'
    audiences: ['api://AzureADTokenExchange']
  }
}]

output environmentsValidated bool = assertOnlyDevDemo
output principalIds array = [for (env, i) in environments: idVerifyExec[i].properties.principalId]
output clientIds array = [for (env, i) in environments: idVerifyExec[i].properties.clientId]
