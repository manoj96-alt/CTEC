// Least-privilege user-assigned managed identities, one per distinct
// authority (Noetva D0 Section X / Noetva I0-R1 Section 13). Never one
// shared identity for multiple purposes.
metadata description = 'User-assigned managed identities for Noetva Azure runtime'

@description('Naming prefix, e.g. noetva-prod-eus2')
param namePrefix string

@description('Azure region')
param location string

@description('Resource tags')
param tags object

@description('GitHub repository in owner/repo form, used only for the federated credential subject')
param githubRepository string

@description('GitHub Actions environment name this identity is federated to (e.g. production)')
param githubEnvironmentName string

@description('Immutable GitHub OIDC subject prefix, repo:<owner>@<owner-id>/<repo>@<repo-id> (CDD-096 s.7.1)')
param githubOidcSubjectPrefix string

@description('Workflow files whose jobs (job_workflow_ref on refs/heads/main) may act as the CI/CD identity (CDD-096 s.7.3)')
param cicdWorkflowFiles array

resource idFrontend 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${namePrefix}-id-frontend'
  location: location
  tags: tags
}

resource idBackend 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${namePrefix}-id-backend'
  location: location
  tags: tags
}

resource idMigration 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${namePrefix}-id-migration'
  location: location
  tags: tags
}

resource idCicd 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${namePrefix}-id-cicd'
  location: location
  tags: tags
}

// GitHub Actions OIDC workload-identity federation -- no AZURE_CLIENT_SECRET
// of any kind is ever stored (Noetva D0 Section AB / I0-R1 Section 14).
// CDD-096 s.7: one credential per authorized WORKFLOW FILE, bound to the
// immutable repository subject, this GitHub environment and refs/heads/main
// (repository OIDC template: repo, context, job_workflow_ref). No name-based
// subject is declared, so a redeploy can never re-create one. Credential
// writes on one identity are serialized (Azure rejects concurrent writes).
@batchSize(1)
resource cicdFederatedCredentials 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = [for wf in cicdWorkflowFiles: {
  parent: idCicd
  name: 'gh-${githubEnvironmentName}-${replace(wf, '.yml', '')}'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: '${githubOidcSubjectPrefix}:environment:${githubEnvironmentName}:job_workflow_ref:${githubRepository}/.github/workflows/${wf}@refs/heads/main'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}]

output frontendIdentityId string = idFrontend.id
output frontendIdentityPrincipalId string = idFrontend.properties.principalId
output frontendIdentityClientId string = idFrontend.properties.clientId

output backendIdentityId string = idBackend.id
output backendIdentityPrincipalId string = idBackend.properties.principalId
output backendIdentityClientId string = idBackend.properties.clientId

output migrationIdentityId string = idMigration.id
output migrationIdentityPrincipalId string = idMigration.properties.principalId
output migrationIdentityClientId string = idMigration.properties.clientId

output cicdIdentityId string = idCicd.id
output cicdIdentityPrincipalId string = idCicd.properties.principalId
output cicdIdentityClientId string = idCicd.properties.clientId
