// Subscription-scoped entry point: creates the environment's isolated
// resource group, then deploys the full Noetva Azure architecture into it
// (Noetva D0 Section BC: single subscription, isolated resource groups per
// environment at this stage of company maturity).
targetScope = 'subscription'

metadata description = 'Noetva Azure production architecture -- entry point'

@description('Environment name: dev | staging | prod | demo')
@allowed([
  'dev'
  'staging'
  'prod'
  'demo'
])
param environmentName string

@description('Azure region')
param location string = 'eastus2'

@description('Naming prefix, e.g. noetva-prod-eus2')
param namePrefix string

@description('Full backend image reference (registry/repo@sha256:digest)')
param backendImageReference string

@description('Full frontend image reference (registry/repo@sha256:digest), built with this environments own OIDC build args')
param frontendImageReference string

param frontendHostname string = ''

@description('CDD-077 R12 / CDD-095 D-06: name of the Azure-managed certificate already provisioned on this environment\'s Container Apps Environment for frontendHostname. Forwarded unchanged to resources.bicep; empty keeps frontendHostname informational only.')
param customDomainCertificateName string = ''

param backendHostname string = ''

@description('OIDC issuer the backend trusts')
param oidcIssuer string

@description('OIDC audience')
param oidcAudience string

@description('OIDC JWKS URL')
param oidcJwksUrl string

@description('OAuth scope-claim name the backend trusts for delegated authorization (Entra External ID: scp; matches Noetva\'s Keycloak default of scope only if explicitly set otherwise).')
param oidcScopeClaim string

@description('JWT claim name carrying the Noetva business-tenant identifier (Entra External ID: a namespaced custom claim, since the bare name "tenant_id" is a Microsoft-reserved JWT claim; local Keycloak: tenant_id).')
param oidcTenantClaim string

@description('CORS origin(s) allowed to call the backend')
param corsOrigins string

@description('ACR SKU: Basic (dev/demo) or Premium (staging/prod) -- Noetva G-R3 Section 7')
@allowed([
  'Basic'
  'Standard'
  'Premium'
])
param acrSku string = 'Basic'

param postgresSkuName string = 'Standard_B2s'
param postgresSkuTier string = 'Burstable'
param postgresStorageGb int = 32
param postgresBackupRetentionDays int = 14
param postgresHaMode string = 'Disabled'

@secure()
param postgresAdminPassword string

@description('CDD-067: false = foundation stage only (RG, networking, PostgreSQL, ACR, Key Vault, Container Apps Environment, managed identities, foundation RBAC); true = also deploy the application tier (backend/frontend Container Apps, migration Job, monitoring alerts), which requires real digest-pinned image references and pre-populated Key Vault secrets to already exist.')
param deployApplicationTier bool = false

@description('CDD-068: false (default, safe) = do not deploy the one-time ADMIN-authority database bootstrap Job. Requires dbBootstrapImageReference and the three secure password parameters below when true.')
param deployDbBootstrapJob bool = false

@description('CDD-068: full db-bootstrap image reference (registry/repo@sha256:digest). Required only when deployDbBootstrapJob=true.')
param dbBootstrapImageReference string = ''

@secure()
@description('CDD-068: PostgreSQL administrator password for the one-time bootstrap Job only. Required only when deployDbBootstrapJob=true.')
param dbBootstrapAdminPassword string = ''

@secure()
@description('CDD-068: password to (re)set for the noetva_app role during bootstrap. Required only when deployDbBootstrapJob=true.')
param dbBootstrapAppPassword string = ''

@secure()
@description('CDD-068: password to (re)set for the noetva_migrate role during bootstrap. Required only when deployDbBootstrapJob=true.')
param dbBootstrapMigratePassword string = ''

@description('CDD-087: false (default, safe) = do not deploy the Golden Demo restore Container Apps Job. Gated entirely independently of deployApplicationTier, mirroring deployDbBootstrapJob.')
param deployGoldenRestoreJob bool = false

param enableNatGateway bool = true
param backendMinReplicas int = 1
param backendMaxReplicas int = 3
param frontendMinReplicas int = 1
param frontendMaxReplicas int = 3
param logRetentionDays int = 30
param alertEmail string
param githubRepository string
param githubEnvironmentName string

@description('Immutable GitHub OIDC subject prefix of this repository (CDD-096 s.7.1). Public metadata (owner and repository IDs), not a secret.')
param githubOidcSubjectPrefix string = 'repo:manoj96-alt@65677204/CTEC@1325924161'

resource rg 'Microsoft.Resources/resourceGroups@2023-07-01' = {
  name: 'rg-noetva-${environmentName}'
  location: location
  tags: {
    environment: environmentName
    application: 'noetva'
    'managed-by': 'bicep'
  }
}

module resources 'resources.bicep' = {
  name: 'noetva-${environmentName}-resources'
  scope: rg
  params: {
    environmentName: environmentName
    location: location
    namePrefix: namePrefix
    backendImageReference: backendImageReference
    frontendImageReference: frontendImageReference
    frontendHostname: frontendHostname
    customDomainCertificateName: customDomainCertificateName
    backendHostname: backendHostname
    oidcIssuer: oidcIssuer
    oidcAudience: oidcAudience
    oidcJwksUrl: oidcJwksUrl
    oidcScopeClaim: oidcScopeClaim
    oidcTenantClaim: oidcTenantClaim
    corsOrigins: corsOrigins
    acrSku: acrSku
    postgresSkuName: postgresSkuName
    postgresSkuTier: postgresSkuTier
    postgresStorageGb: postgresStorageGb
    postgresBackupRetentionDays: postgresBackupRetentionDays
    postgresHaMode: postgresHaMode
    postgresAdminPassword: postgresAdminPassword
    deployApplicationTier: deployApplicationTier
    deployDbBootstrapJob: deployDbBootstrapJob
    dbBootstrapImageReference: dbBootstrapImageReference
    dbBootstrapAdminPassword: dbBootstrapAdminPassword
    dbBootstrapAppPassword: dbBootstrapAppPassword
    dbBootstrapMigratePassword: dbBootstrapMigratePassword
    deployGoldenRestoreJob: deployGoldenRestoreJob
    enableNatGateway: enableNatGateway
    backendMinReplicas: backendMinReplicas
    backendMaxReplicas: backendMaxReplicas
    frontendMinReplicas: frontendMinReplicas
    frontendMaxReplicas: frontendMaxReplicas
    logRetentionDays: logRetentionDays
    alertEmail: alertEmail
    githubRepository: githubRepository
    githubEnvironmentName: githubEnvironmentName
    githubOidcSubjectPrefix: githubOidcSubjectPrefix
  }
}

output resourceGroupName string = resources.outputs.resourceGroupName
// CDD-067: backendFqdn/frontendFqdn are only meaningful once deployApplicationTier
// deploys the Container Apps that produce them; resources.bicep itself guards
// these the same way (empty string when the application tier is not deployed).
output backendFqdn string = resources.outputs.backendFqdn
output frontendFqdn string = resources.outputs.frontendFqdn
output natGatewayEgressIp string = resources.outputs.natGatewayEgressIp
output acrLoginServer string = resources.outputs.acrLoginServer
output keyVaultUri string = resources.outputs.keyVaultUri
output postgresServerFqdn string = resources.outputs.postgresServerFqdn
output cicdIdentityClientId string = resources.outputs.cicdIdentityClientId
output dbBootstrapJobName string = resources.outputs.dbBootstrapJobName
output goldenRestoreJobName string = resources.outputs.goldenRestoreJobName
