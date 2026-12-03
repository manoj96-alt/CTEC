// Resource-group-scoped composition of every Noetva Azure resource
// (Noetva D0 Section BM: Container Apps + PostgreSQL Flexible Server +
// Entra External ID + Key Vault + ACR + VNet/NAT + Log Analytics).
// Deployed by main.bicep into a resource group dedicated to one
// environment (dev | staging | prod | demo) -- production never shares
// state with any other environment (Noetva D0 Section AI).
targetScope = 'resourceGroup'

metadata description = 'Noetva Azure production architecture -- resource-group composition'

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

@description('Full backend image reference (registry/repo@sha256:digest). Must be an immutable digest, never a mutable tag (Noetva D0 Section O).')
param backendImageReference string

@description('Full frontend image reference (registry/repo@sha256:digest), built with THIS environments own NEXT_PUBLIC_OIDC_* build args (Noetva I0-R1 Section 28/W: frontend images are environment-specific, never promoted unchanged across environments).')
param frontendImageReference string

@description('Public custom hostname the frontend is reachable on, e.g. app.noetva.ai. Purely informational (no binding created) unless customDomainCertificateName is also set (CDD-077 R12) -- no DNS/cert resource is ever created against a domain that does not yet exist.')
param frontendHostname string = ''

@description('CDD-077 R12: name of an Azure-managed certificate already provisioned on this Container Apps Environment (via `az containerapp env certificate create`, which performs the real CNAME/TXT domain-control-validation Bicep cannot reproduce) for frontendHostname. Empty by default -- when empty, frontendHostname remains purely informational and no custom-domain binding is created.')
param customDomainCertificateName string = ''

@description('Public hostname the backend will eventually be reachable on (informational only in R1)')
param backendHostname string = ''

@description('OIDC issuer the backend trusts (Entra External ID tenant issuer URL once provisioned)')
param oidcIssuer string

@description('OIDC audience: the backend API app registration\'s bare Application (client) ID GUID -- NOT its Application ID URI. Microsoft Entra v2.0 access tokens always set aud to the client ID GUID for a custom API (CDD-076); the App ID URI is used only to qualify scope requests (CDD-074) and to route claims mapping onto the access token (CDD-073), never as the token audience.')
param oidcAudience string

@description('OIDC JWKS URL')
param oidcJwksUrl string

@description('OAuth scope-claim name the backend trusts for delegated authorization (Entra External ID: scp; matches Noetva\'s Keycloak default of scope only if explicitly set otherwise).')
param oidcScopeClaim string

@description('JWT claim name carrying the Noetva business-tenant identifier (Entra External ID: a namespaced custom claim, since the bare name "tenant_id" is a Microsoft-reserved JWT claim; local Keycloak: tenant_id).')
param oidcTenantClaim string

@description('CORS origin(s) allowed to call the backend -- must be the exact frontend origin, no wildcard in staging/prod (Noetva I0-R1 Section 29)')
param corsOrigins string

@description('ACR SKU: Basic (dev/demo) or Premium (staging/prod) -- Noetva G-R3 Section 7')
@allowed([
  'Basic'
  'Standard'
  'Premium'
])
param acrSku string = 'Basic'

@description('PostgreSQL compute SKU name')
param postgresSkuName string = 'Standard_B2s'

@description('PostgreSQL compute SKU tier')
param postgresSkuTier string = 'Burstable'

@description('PostgreSQL storage size in GiB')
param postgresStorageGb int = 32

@description('PostgreSQL backup retention in days')
param postgresBackupRetentionDays int = 14

@description('PostgreSQL HA mode: Disabled | ZoneRedundant')
param postgresHaMode string = 'Disabled'

@secure()
@description('PostgreSQL administrator (break-glass ADMIN authority) password, supplied at deploy time only, never committed')
param postgresAdminPassword string

@description('CDD-067: false = foundation stage only; true = also deploy the application tier (backend/frontend Container Apps, migration Job, monitoring alerts). Foundation stage must converge safely without any application-tier prerequisite (real image digests, populated Key Vault secrets) existing yet.')
param deployApplicationTier bool = false

@description('CDD-068: false (default, safe) = do not deploy the one-time ADMIN-authority database bootstrap Job; true = deploy it. Requires the bootstrap image reference and the three secure password parameters below to be supplied. Never appears in a normal deployment unless explicitly enabled.')
param deployDbBootstrapJob bool = false

@description('CDD-068: full db-bootstrap image reference (registry/repo@sha256:digest). Required only when deployDbBootstrapJob=true.')
param dbBootstrapImageReference string = ''

@secure()
@description('CDD-068: PostgreSQL administrator password for the one-time bootstrap Job only -- delivered exclusively via this secure parameter, never Key Vault. Required only when deployDbBootstrapJob=true.')
param dbBootstrapAdminPassword string = ''

@secure()
@description('CDD-068: password to (re)set for the noetva_app role during bootstrap -- the operator uses this same value when later populating the ctec-database-url Key Vault secret. Required only when deployDbBootstrapJob=true.')
param dbBootstrapAppPassword string = ''

@secure()
@description('CDD-068: password to (re)set for the noetva_migrate role during bootstrap -- the operator uses this same value when later populating the ctec-migration-database-url Key Vault secret. Required only when deployDbBootstrapJob=true.')
param dbBootstrapMigratePassword string = ''

@description('CDD-087: false (default, safe) = do not deploy the Golden Demo restore Container Apps Job; true = deploy it. Gated entirely independently of deployApplicationTier, mirroring deployDbBootstrapJob\'s own precedent -- restore must be invokable even when the backend/frontend Container Apps are scaled to zero replicas. Never appears in a normal deployment unless explicitly enabled.')
param deployGoldenRestoreJob bool = false

@description('CDD-095 D-01: Container Apps Environment workload profiles (live parity: Consumption only).')
param containerAppsWorkloadProfiles array = [
  {
    name: 'Consumption'
    workloadProfileType: 'Consumption'
  }
]

@description('Whether to provision a NAT Gateway for deterministic egress (required staging/prod, optional dev)')
param enableNatGateway bool = true

@description('Backend min replica count')
param backendMinReplicas int = 1

@description('Backend max replica count')
param backendMaxReplicas int = 3

@description('Frontend min replica count')
param frontendMinReplicas int = 1

@description('Frontend max replica count')
param frontendMaxReplicas int = 3

@description('Log retention in days')
param logRetentionDays int = 30

@description('Alert notification email')
param alertEmail string

@description('GitHub repository in owner/repo form')
param githubRepository string

@description('GitHub Actions environment name federated for this Azure environment')
param githubEnvironmentName string

@description('Immutable GitHub OIDC subject prefix (CDD-096 s.7.1)')
param githubOidcSubjectPrefix string

// Deterministic lifecycle/FinOps tags (Noetva G-R2 Section AG / I-R2
// Section 29), computed purely from `environmentName` -- no environment
// parameter file needed to change for this, and no free-text tag value is
// ever operator-entered.
var lifecycleTagsByEnvironment = {
  dev: { lifecyclePolicy: 'dormant-by-default', autoShutdown: 'true', purpose: 'engineering', customerFacing: 'false' }
  staging: { lifecyclePolicy: 'dormant-except-validation-window', autoShutdown: 'true', purpose: 'validation', customerFacing: 'false' }
  demo: { lifecyclePolicy: 'dormant-by-default-ttl', autoShutdown: 'true', purpose: 'demo', customerFacing: 'true' }
  prod: { lifecyclePolicy: 'always-on', autoShutdown: 'false', purpose: 'production', customerFacing: 'true' }
}
var lifecycleTags = lifecycleTagsByEnvironment[environmentName]

var tags = {
  environment: environmentName
  application: 'noetva'
  'managed-by': 'bicep'
  'lifecycle-policy': lifecycleTags.lifecyclePolicy
  'auto-shutdown': lifecycleTags.autoShutdown
  owner: 'noetva-engineering'
  purpose: lifecycleTags.purpose
  'customer-facing': lifecycleTags.customerFacing
  'cost-center': 'noetva-${environmentName}'
}

module identities 'modules/managed-identities.bicep' = {
  name: 'identities'
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    githubRepository: githubRepository
    githubEnvironmentName: githubEnvironmentName
    githubOidcSubjectPrefix: githubOidcSubjectPrefix
    // CDD-096 s.7.3: deploy everywhere; the Golden restore only in demo.
    cicdWorkflowFiles: environmentName == 'demo' ? ['azure-deploy.yml', 'azure-golden-demo-restore.yml'] : ['azure-deploy.yml']
  }
}

module network 'modules/network.bicep' = {
  name: 'network'
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    enableNatGateway: enableNatGateway
  }
}

module monitoringBootstrap 'modules/monitoring-workspace-only.bicep' = {
  name: 'monitoring-workspace-only'
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    logRetentionDays: logRetentionDays
  }
}

module keyVault 'modules/keyvault.bicep' = {
  name: 'keyvault'
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    enablePurgeProtection: environmentName == 'prod'
    logAnalyticsWorkspaceId: monitoringBootstrap.outputs.logAnalyticsWorkspaceId
  }
}

module acr 'modules/acr.bicep' = {
  name: 'acr'
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    acrSku: acrSku
    logAnalyticsWorkspaceId: monitoringBootstrap.outputs.logAnalyticsWorkspaceId
  }
}

module postgres 'modules/postgresql.bicep' = {
  name: 'postgres'
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    delegatedSubnetId: network.outputs.postgresSubnetId
    privateDnsZoneId: network.outputs.postgresPrivateDnsZoneId
    skuName: postgresSkuName
    skuTier: postgresSkuTier
    storageSizeGb: postgresStorageGb
    backupRetentionDays: postgresBackupRetentionDays
    highAvailabilityMode: postgresHaMode
    administratorPassword: postgresAdminPassword
  }
}

// CDD-077 R12: represents (never creates) an Azure-managed certificate
// already provisioned via `az containerapp env certificate create` -- the
// real CNAME/TXT domain-control-validation flow that command performs is
// not something a plain Bicep `create` can reproduce, so this is an
// `existing` lookup only, purely so the eventual customDomains binding
// below is source-represented rather than CLI-only drift. Absent for
// every environment/parameter file except dev's once customDomainCertificateName
// is set there.
resource customDomainCertificate 'Microsoft.App/managedEnvironments/managedCertificates@2024-03-01' existing = if (!empty(customDomainCertificateName)) {
  name: '${namePrefix}-cae/${customDomainCertificateName}'
}

module containerAppsEnvironment 'modules/container-apps-environment.bicep' = {
  name: 'container-apps-environment'
  params: {
    namePrefix: namePrefix
    location: location
    tags: tags
    infrastructureSubnetId: network.outputs.containerAppsSubnetId
    logAnalyticsWorkspaceId: monitoringBootstrap.outputs.logAnalyticsWorkspaceId
    logAnalyticsCustomerId: monitoringBootstrap.outputs.logAnalyticsCustomerId
    logAnalyticsSharedKey: monitoringBootstrap.outputs.logAnalyticsSharedKey
    workloadProfiles: containerAppsWorkloadProfiles
  }
}

module roleAssignments 'modules/role-assignments.bicep' = {
  name: 'role-assignments'
  params: {
    acrId: acr.outputs.registryId
    keyVaultId: keyVault.outputs.keyVaultId
    frontendPrincipalId: identities.outputs.frontendIdentityPrincipalId
    backendPrincipalId: identities.outputs.backendIdentityPrincipalId
    migrationPrincipalId: identities.outputs.migrationIdentityPrincipalId
    // CDD-096 s.10.1: named-secret grants exist only once their consumers are
    // deployed (the operator populates the secrets between the two passes).
    grantBackendSecrets: deployApplicationTier || deployGoldenRestoreJob
    grantMigrationSecrets: deployApplicationTier
  }
}

var backendEnvVars = [
  { name: 'CTEC_ENVIRONMENT', value: environmentName == 'prod' ? 'production' : 'development' }
  { name: 'CTEC_LOG_LEVEL', value: 'INFO' }
  { name: 'CTEC_CORS_ORIGINS', value: corsOrigins }
  { name: 'CTEC_OIDC_ISSUER', value: oidcIssuer }
  { name: 'CTEC_OIDC_AUDIENCE', value: oidcAudience }
  { name: 'CTEC_OIDC_JWKS_URL', value: oidcJwksUrl }
  { name: 'CTEC_OIDC_SCOPE_CLAIM', value: oidcScopeClaim }
  { name: 'CTEC_OIDC_TENANT_CLAIM', value: oidcTenantClaim }
  { name: 'CTEC_RUNTIME_HANDOFF_KEY_ID', value: 'primary' }
]

// CDD-070: envName is the container environment-variable name the backend's
// pydantic-settings (env_prefix="CTEC_") actually reads -- distinct from the
// Key Vault secret / Container Apps secret name (`name`), never derived from
// it algorithmically.
var backendSecretRefs = [
  { name: 'ctec-database-url', envName: 'CTEC_DATABASE_URL', keyVaultUrl: '${keyVault.outputs.keyVaultUri}secrets/ctec-database-url' }
  { name: 'ctec-runtime-handoff-key', envName: 'CTEC_RUNTIME_HANDOFF_KEY', keyVaultUrl: '${keyVault.outputs.keyVaultUri}secrets/ctec-runtime-handoff-key' }
]

module backendApp 'modules/container-app.bicep' = if (deployApplicationTier) {
  // CDD-096 s.10.1: its Key Vault references resolve only through the named-secret grants.
  dependsOn: [roleAssignments]
  name: 'backend-app'
  params: {
    name: '${namePrefix}-backend'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    imageReference: backendImageReference
    managedIdentityId: identities.outputs.backendIdentityId
    acrLoginServer: acr.outputs.registryLoginServer
    targetPort: 8000
    // Bypasses docker-entrypoint.sh entirely -- starts uvicorn directly, no
    // migration, no seeding (Noetva I0-R1 Section 22/23 critical invariant).
    commandOverride: [
      'uvicorn'
      'app.main:app'
      '--host'
      '0.0.0.0'
      '--port'
      '8000'
    ]
    envVars: backendEnvVars
    keyVaultSecretRefs: backendSecretRefs
    healthProbePath: '/health'
    minReplicas: backendMinReplicas
    maxReplicas: backendMaxReplicas
  }
}

module migrationJob 'modules/container-apps-job-migration.bicep' = if (deployApplicationTier) {
  // CDD-096 s.10.1: its Key Vault references resolve only through the named-secret grants.
  dependsOn: [roleAssignments]
  name: 'migration-job'
  params: {
    name: '${namePrefix}-migrate'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    imageReference: backendImageReference
    managedIdentityId: identities.outputs.migrationIdentityId
    acrLoginServer: acr.outputs.registryLoginServer
    envVars: []
    // CDD-067 Defect 3 correction: this secret must be the migration role's
    // OWN full connection string (postgresql+psycopg://noetva_migrate:...),
    // never the mismatched/undocumented "postgres-migration-role-password"
    // name the original source referenced -- ctec-migration-database-url is
    // the exact name the governed bootstrap runbook populates.
    keyVaultSecretRefs: [
      { name: 'ctec-database-url', envName: 'CTEC_DATABASE_URL', keyVaultUrl: '${keyVault.outputs.keyVaultUri}secrets/ctec-migration-database-url' }
    ]
  }
}

module frontendApp 'modules/container-app.bicep' = if (deployApplicationTier) {
  name: 'frontend-app'
  params: {
    name: '${namePrefix}-frontend'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    imageReference: frontendImageReference
    managedIdentityId: identities.outputs.frontendIdentityId
    acrLoginServer: acr.outputs.registryLoginServer
    targetPort: 3000
    commandOverride: []
    envVars: []
    keyVaultSecretRefs: []
    // CDD-070: the frontend owns its own truthful, dependency-free health
    // route (frontend/app/health/route.ts) -- it must never inherit
    // backend's /health via a shared module default.
    healthProbePath: '/health'
    minReplicas: frontendMinReplicas
    maxReplicas: frontendMaxReplicas
    // CDD-077 R12: only bound when both frontendHostname and
    // customDomainCertificateName are set (dev today; every other
    // environment's parameter file leaves both empty, so this remains []).
    customDomains: (!empty(frontendHostname) && !empty(customDomainCertificateName)) ? [
      { name: frontendHostname, certificateId: customDomainCertificate.id }
    ] : []
  }
}

// CDD-067: alerts reference the migration Job's resource ID, so they can
// only be created once the application tier (which creates that Job) is
// itself being deployed -- gated identically, not a new/independent condition.
module monitoringAlerts 'modules/monitoring-alerts-only.bicep' = if (deployApplicationTier) {
  name: 'monitoring-alerts-only'
  params: {
    namePrefix: namePrefix
    tags: tags
    alertEmail: alertEmail
    postgresServerId: postgres.outputs.serverId
    // Null-forgiving: this module is gated by the identical deployApplicationTier
    // condition that gates migrationJob, so if this module deploys at all,
    // migrationJob is guaranteed non-null.
    migrationJobId: migrationJob!.outputs.jobId
  }
}

// CDD-068: one-time (or credential-rotation-time) ADMIN-authority database
// bootstrap Job, gated entirely independently of deployApplicationTier --
// it must be usable to establish DB roles BEFORE the application tier's
// prerequisites (populated Key Vault secrets) can exist at all. Contains
// zero Key Vault reference of any kind; its own self-contained identity
// receives AcrPull only. See modules/container-apps-job-db-bootstrap.bicep.
module dbBootstrapJob 'modules/container-apps-job-db-bootstrap.bicep' = if (deployDbBootstrapJob) {
  name: 'db-bootstrap-job'
  params: {
    name: '${namePrefix}-db-bootstrap'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    acrId: acr.outputs.registryId
    acrLoginServer: acr.outputs.registryLoginServer
    imageReference: dbBootstrapImageReference
    postgresHost: postgres.outputs.serverFqdn
    postgresAdminPassword: dbBootstrapAdminPassword
    postgresAppPassword: dbBootstrapAppPassword
    postgresMigratePassword: dbBootstrapMigratePassword
  }
}

// CDD-087 §7: Golden Demo restore Container Apps Job, gated entirely
// independently of deployApplicationTier -- mirroring dbBootstrapJob's own
// independent-gating precedent, so restore is invokable even when the
// backend/frontend Container Apps are scaled to zero replicas. Reuses the
// backend Container App's own managed identity and the existing
// `ctec-database-url` (noetva_app role) Key Vault secret -- no new
// identity, no new DB role, no new secret (CDD-087 §11).
module goldenRestoreJob 'modules/container-apps-job-golden-restore.bicep' = if (deployGoldenRestoreJob) {
  // CDD-096 s.10.1: its Key Vault references resolve only through the named-secret grants.
  dependsOn: [roleAssignments]
  name: 'golden-restore-job'
  params: {
    name: '${namePrefix}-golden-restore'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    imageReference: backendImageReference
    managedIdentityId: identities.outputs.backendIdentityId
    acrLoginServer: acr.outputs.registryLoginServer
    envVars: [
      { name: 'CTEC_ENVIRONMENT', value: 'demo' }
      { name: 'CTEC_GOLDEN_DEMO_RESTORE_ALLOWED', value: 'true' }
      { name: 'CTEC_GOLDEN_RESTORE_EXPECTED_HOST', value: postgres.outputs.serverFqdn }
    ]
    keyVaultSecretRefs: [
      { name: 'ctec-database-url', envName: 'CTEC_DATABASE_URL', keyVaultUrl: '${keyVault.outputs.keyVaultUri}secrets/ctec-database-url' }
    ]
  }
}

// Lifecycle-aware alert suppression (Noetva G-R3 Section 10/11) -- only
// for lifecycle-managed environments. `prod` never receives this
// resource: it has no lifecycle workflows to toggle it, and its
// availability alerts must never be suppressible by construction, not
// merely by policy.
module lifecycleAlertSuppression 'modules/lifecycle-alert-suppression.bicep' = if (environmentName != 'prod') {
  name: 'lifecycle-alert-suppression'
  params: {
    namePrefix: namePrefix
    tags: tags
  }
}

output resourceGroupName string = resourceGroup().name
// CDD-067: empty string when the application tier is not deployed yet --
// these outputs are only meaningful once deployApplicationTier=true creates
// the Container Apps that produce a real FQDN.
output backendFqdn string = deployApplicationTier ? backendApp!.outputs.fqdn : ''
output frontendFqdn string = deployApplicationTier ? frontendApp!.outputs.fqdn : ''
output natGatewayEgressIp string = network.outputs.natGatewayEgressIp
output acrLoginServer string = acr.outputs.registryLoginServer
output keyVaultUri string = keyVault.outputs.keyVaultUri
output postgresServerFqdn string = postgres.outputs.serverFqdn
output cicdIdentityClientId string = identities.outputs.cicdIdentityClientId
// CDD-068: empty string when the bootstrap Job is not deployed. Never a
// secret -- the Job's name is not sensitive.
output dbBootstrapJobName string = deployDbBootstrapJob ? dbBootstrapJob!.outputs.jobName : ''
// CDD-087: empty string when the Golden restore Job is not deployed. Never
// a secret -- the Job's name is not sensitive.
output goldenRestoreJobName string = deployGoldenRestoreJob ? goldenRestoreJob!.outputs.jobName : ''
// Informational only (Noetva I0-R1 Section 33): no DNS/certificate resource
// is created against these hostnames since no real domain is authorized yet
// (D0 Section AU/T -- do not invent a production domain). Surfaced here so
// the operator can see, post-deploy, which hostname this environment's
// Container App FQDN (above) must eventually be mapped to via a CNAME plus
// a Container Apps custom-domain + managed-certificate binding.
output frontendHostnameTarget string = frontendHostname
output backendHostnameTarget string = backendHostname
