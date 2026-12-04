// CDD-095 AZCO-I2 (s.19.2, D-02/D-03/D-04/D-07): RG-scoped recreation of the
// EPHEMERAL application tier ONLY (CDD-095 s.9): the managed environment
// (+ its diagnostic setting), the backend and frontend apps, the migrate job
// and, in Demo, the golden-restore job. Used by Resume (AZCO-I3) and by the
// I2-RT what-if parity gate (V4-I2). Never deployed by any phase until its
// own runtime authorization.
//
// What this template deliberately does NOT contain (V1 static checks enforce
// every line):
// - no PostgreSQL, network, Key Vault, ACR or managed-identity resource, and
//   no admin/password parameter (D-07): permanent resources are referenced by
//   deterministic name or resource ID only;
// - no role assignment, role definition or federated credential (CDD-096
//   s.19). Recreating the apps removes their resource-scoped assignments;
//   Resume stops at the CDD-096 s.12 operator checkpoint to re-apply them;
// - no db-verify job (it is recreated by db-verify-deploy.bicep with its own
//   identity) and never the db-bootstrap job (G-4, DR-BOOTSTRAP-001);
// - no managed certificate: issuance is validation-gated (CDD-095 s.15.1
//   step 6). A binding references a certificate by NAME on the recreated
//   environment, never an old certificate resource ID;
// - no environment-generated FQDN, static IP or mutable image tag.
//
// Every input that could break those rules is refused by ARM fail() before
// any resource is created: every resource name derives from `guardedPrefix`.
targetScope = 'resourceGroup'

metadata description = 'CDD-095 AZCO-I2: application-tier recreation (Resume); ephemeral tier only'

@description('Lifecycle-managed environment (H-10: dev and demo only)')
@allowed([
  'dev'
  'demo'
])
param environmentName string

@description('Azure region. The naming convention (-eus2) pins it.')
@allowed([
  'eastus2'
])
param location string = 'eastus2'

// ---- images (D-03, I2-A03): one exact digest per app and per job ----------
// The registry and repository are derived from the environment; only the
// digest is supplied, so a mutable tag, a foreign registry or a cross-
// environment image is structurally impossible. The migrate and golden-
// restore digests are separate inputs and are never inferred from the
// backend digest (live Dev and Demo: the migrate digest differs).

@description('Backend app image digest (sha256:<64 lowercase hex>), from the protected recreation record')
@minLength(71)
@maxLength(71)
param backendImageDigest string

@description('Frontend app image digest (sha256:<64 lowercase hex>)')
@minLength(71)
@maxLength(71)
param frontendImageDigest string

@description('Migrate job image digest (sha256:<64 lowercase hex>). Independent of the backend digest.')
@minLength(71)
@maxLength(71)
param migrateImageDigest string

@description('Golden-restore job image digest (sha256:<64 lowercase hex>). Required in demo; must be empty in dev (the job exists only in demo).')
param goldenRestoreImageDigest string = ''

// ---- backend configuration (D-04: captured in the protected recreation ----
// record; OPERATIONALLY-SENSITIVE values are supplied at deploy time only)

@description('OIDC issuer the backend trusts (OS; from the recreation record)')
param oidcIssuer string

@description('OIDC audience: the backend API client ID GUID (OS; from the recreation record)')
param oidcAudience string

@description('OIDC JWKS URL (OS; from the recreation record)')
param oidcJwksUrl string

@description('OAuth scope-claim name (live: scp)')
param oidcScopeClaim string

@description('Business-tenant claim name (live: noetva_tenant_id)')
param oidcTenantClaim string

@description('Backend CORS origins, a JSON array string exactly as recorded. Must contain the stable frontend origin (G-1) and https origins only; never a wildcard.')
param corsOrigins string

// ---- scale (source values; equal to the dev/demo parameter files and live) -

@description('Backend min replicas (dev/demo invariant: 0)')
@allowed([
  0
])
param backendMinReplicas int = 0

@description('Backend max replicas (dev/demo parameter files and live: 1)')
@minValue(1)
@maxValue(3)
param backendMaxReplicas int = 1

@description('Frontend min replicas (dev/demo invariant: 0)')
@allowed([
  0
])
param frontendMinReplicas int = 0

@description('Frontend max replicas (dev/demo parameter files and live: 1)')
@minValue(1)
@maxValue(3)
param frontendMaxReplicas int = 1

// ---- custom domains (G-1, CDD-095 s.15.1) --------------------------------
// The hostnames are fixed by environment (G-1); only the binding stage is an
// input. None = Resume step 1 (no binding). Disabled = after `hostname add`
// (step 5). SniEnabled = after certificate issuance and binding (step 7) and
// for the V4-I2 what-if parity check against live.

@description('Frontend custom-domain binding stage')
@allowed([
  'None'
  'Disabled'
  'SniEnabled'
])
param frontendCustomDomainBinding string

@description('Name of the managed certificate on the RECREATED environment for the frontend hostname. Required exactly when frontendCustomDomainBinding = SniEnabled.')
param frontendCertificateName string = ''

@description('Backend custom-domain binding stage (api-<env>.noetva.ai)')
@allowed([
  'None'
  'Disabled'
  'SniEnabled'
])
param backendCustomDomainBinding string

@description('Name of the managed certificate on the RECREATED environment for the backend hostname. Required exactly when backendCustomDomainBinding = SniEnabled.')
param backendCertificateName string = ''

// ---- deterministic revision naming (CDD-097 s.6, AM-R1) -------------------
@description('Resume revision suffix: exactly azco-<generation> (1..999999, no leading zero). Empty only for the V4-I2 what-if parity run.')
param revisionSuffix string = ''

// ---- derived names (deterministic; identical to main.bicep's modules) ----

var namePrefix = 'noetva-${environmentName}-eus2'
var isDemo = environmentName == 'demo'

// G-1 stable endpoints. api.noetva.ai is reserved for production.
var stableHostnames = {
  dev: {
    frontend: 'app.noetva.ai'
    backend: 'api-dev.noetva.ai'
  }
  demo: {
    frontend: 'demo.noetva.ai'
    backend: 'api-demo.noetva.ai'
  }
}
var frontendHostname = stableHostnames[environmentName].frontend
var backendHostname = stableHostnames[environmentName].backend

// Live parity (D-01): a workload-profiles environment with Consumption only;
// every app and job runs on that same profile.
var workloadProfileName = 'Consumption'
var workloadProfiles = [
  {
    name: workloadProfileName
    workloadProfileType: 'Consumption'
  }
]

// Azure public cloud, eastus2 only (location is pinned): literal suffixes keep
// every derived reference byte-comparable with the live configuration.
var acrLoginServer = '${replace('${namePrefix}acr', '-', '')}.azurecr.io'
#disable-next-line no-hardcoded-env-urls // public cloud by construction; equals the live keyVaultUrl byte-for-byte
var keyVaultUri = 'https://${namePrefix}-kv.vault.azure.net/'
var postgresHost = '${namePrefix}-pg.postgres.database.azure.com'

// Identities are referenced by resource ID only (CDD-096 s.19), and only the
// three the original resources carry.
var backendIdentityId = resourceId('Microsoft.ManagedIdentity/userAssignedIdentities', '${namePrefix}-id-backend')
var frontendIdentityId = resourceId('Microsoft.ManagedIdentity/userAssignedIdentities', '${namePrefix}-id-frontend')
var migrationIdentityId = resourceId('Microsoft.ManagedIdentity/userAssignedIdentities', '${namePrefix}-id-migration')

// Tags: identical to resources.bicep for dev and demo.
var lifecycleTagsByEnvironment = {
  dev: { lifecyclePolicy: 'dormant-by-default', autoShutdown: 'true', purpose: 'engineering', customerFacing: 'false' }
  demo: { lifecyclePolicy: 'dormant-by-default-ttl', autoShutdown: 'true', purpose: 'demo', customerFacing: 'true' }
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

// ---- input guards (evaluated before any resource is created) -------------

func isDigest(d string) bool =>
  length(d) == 71 && startsWith(d, 'sha256:') && empty(filter(range(7, 64), i => !contains('0123456789abcdef', substring(d, i, 1))))

// Ternaries compile to the lazily evaluated if(): no substring() of a short value.
func isRevisionSuffix(s string) bool =>
  empty(s) ? true : ((length(s) < 6 || length(s) > 11) ? false : (startsWith(s, 'azco-') && substring(s, 5, 1) != '0' && empty(filter(range(5, length(s) - 5), i => !contains('0123456789', substring(s, i, 1))))))

func isBindingConsistent(stage string, certificateName string) bool =>
  stage == 'SniEnabled' ? !empty(certificateName) : empty(certificateName)

var corsList = json(corsOrigins)
var corsValid = !empty(corsList) && !contains(corsOrigins, '*') && empty(filter(corsList, o => !startsWith(string(o), 'https://')))

var inputErrors = concat(
  resourceGroup().name == 'rg-noetva-${environmentName}' ? [] : ['resource group must be rg-noetva-${environmentName}'],
  isDigest(backendImageDigest) ? [] : ['backendImageDigest is not sha256:<64 lowercase hex>'],
  isDigest(frontendImageDigest) ? [] : ['frontendImageDigest is not sha256:<64 lowercase hex>'],
  isDigest(migrateImageDigest) ? [] : ['migrateImageDigest is not sha256:<64 lowercase hex>'],
  isDemo
    ? (isDigest(goldenRestoreImageDigest) ? [] : ['demo requires goldenRestoreImageDigest (sha256:<64 lowercase hex>)'])
    : (empty(goldenRestoreImageDigest) ? [] : ['goldenRestoreImageDigest must be empty outside demo']),
  corsValid ? [] : ['corsOrigins must be a non-empty JSON array of https origins without a wildcard'],
  isRevisionSuffix(revisionSuffix) ? [] : ['revisionSuffix must be empty or azco-<generation> (1..999999, no leading zero)'],
  contains(corsList, 'https://${frontendHostname}') ? [] : ['corsOrigins must contain https://${frontendHostname} (G-1)'],
  isBindingConsistent(frontendCustomDomainBinding, frontendCertificateName) ? [] : ['frontendCertificateName is required exactly when frontendCustomDomainBinding is SniEnabled'],
  isBindingConsistent(backendCustomDomainBinding, backendCertificateName) ? [] : ['backendCertificateName is required exactly when backendCustomDomainBinding is SniEnabled']
)
var guardedPrefix = empty(inputErrors) ? namePrefix : fail('app-tier-resume refused: ${join(inputErrors, '; ')}')

var caeName = '${guardedPrefix}-cae'

func domainBinding(stage string, hostname string, caeName string, certificateName string) array =>
  stage == 'None'
    ? []
    : [
        stage == 'SniEnabled'
          ? {
              name: hostname
              bindingType: 'SniEnabled'
              certificateId: resourceId('Microsoft.App/managedEnvironments/managedCertificates', caeName, certificateName)
            }
          : {
              name: hostname
              bindingType: 'Disabled'
            }
      ]

// ---- secret references: named secrets only, unchanged (CDD-096 s.10.1) ----

var backendSecretRefs = [
  { name: 'ctec-database-url', envName: 'CTEC_DATABASE_URL', keyVaultUrl: '${keyVaultUri}secrets/ctec-database-url' }
  { name: 'ctec-runtime-handoff-key', envName: 'CTEC_RUNTIME_HANDOFF_KEY', keyVaultUrl: '${keyVaultUri}secrets/ctec-runtime-handoff-key' }
]
var migrateSecretRefs = [
  { name: 'ctec-database-url', envName: 'CTEC_DATABASE_URL', keyVaultUrl: '${keyVaultUri}secrets/ctec-migration-database-url' }
]
var goldenRestoreSecretRefs = [
  { name: 'ctec-database-url', envName: 'CTEC_DATABASE_URL', keyVaultUrl: '${keyVaultUri}secrets/ctec-database-url' }
]

// Identical, in names and order, to resources.bicep's backendEnvVars.
var backendEnvVars = [
  { name: 'CTEC_ENVIRONMENT', value: 'development' }
  { name: 'CTEC_LOG_LEVEL', value: 'INFO' }
  { name: 'CTEC_CORS_ORIGINS', value: corsOrigins }
  { name: 'CTEC_OIDC_ISSUER', value: oidcIssuer }
  { name: 'CTEC_OIDC_AUDIENCE', value: oidcAudience }
  { name: 'CTEC_OIDC_JWKS_URL', value: oidcJwksUrl }
  { name: 'CTEC_OIDC_SCOPE_CLAIM', value: oidcScopeClaim }
  { name: 'CTEC_OIDC_TENANT_CLAIM', value: oidcTenantClaim }
  { name: 'CTEC_RUNTIME_HANDOFF_KEY_ID', value: 'primary' }
]

var goldenRestoreEnvVars = [
  { name: 'CTEC_ENVIRONMENT', value: 'demo' }
  { name: 'CTEC_GOLDEN_DEMO_RESTORE_ALLOWED', value: 'true' }
  { name: 'CTEC_GOLDEN_RESTORE_EXPECTED_HOST', value: postgresHost }
]

// ---- permanent dependencies, read only -------------------------------------
// The workspace is read for the environment's log configuration exactly as
// resources.bicep does (D-10 / H-15: the shared-key read is the I3
// hibernation identity's only workspace right).
resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: '${namePrefix}-log'
}

// ---- ephemeral tier ---------------------------------------------------------

module containerAppsEnvironment 'modules/container-apps-environment.bicep' = {
  name: '${guardedPrefix}-azco-resume-environment'
  params: {
    namePrefix: guardedPrefix
    location: location
    tags: tags
    infrastructureSubnetId: resourceId('Microsoft.Network/virtualNetworks/subnets', '${namePrefix}-vnet', 'snet-container-apps')
    logAnalyticsWorkspaceId: logAnalytics.id
    logAnalyticsCustomerId: logAnalytics.properties.customerId
    logAnalyticsSharedKey: logAnalytics.listKeys().primarySharedKey
    workloadProfiles: workloadProfiles
  }
}

module backendApp 'modules/container-app.bicep' = {
  name: '${guardedPrefix}-azco-resume-backend'
  params: {
    name: '${guardedPrefix}-backend'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    workloadProfileName: workloadProfileName
    imageReference: '${acrLoginServer}/noetva/backend@${backendImageDigest}'
    managedIdentityId: backendIdentityId
    acrLoginServer: acrLoginServer
    targetPort: 8000
    // Starts uvicorn only, never the image entrypoint (no migration on start).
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
    customDomains: domainBinding(backendCustomDomainBinding, backendHostname, caeName, backendCertificateName)
    revisionSuffix: revisionSuffix
  }
}

module frontendApp 'modules/container-app.bicep' = {
  name: '${guardedPrefix}-azco-resume-frontend'
  params: {
    name: '${guardedPrefix}-frontend'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    workloadProfileName: workloadProfileName
    imageReference: '${acrLoginServer}/noetva/frontend@${frontendImageDigest}'
    managedIdentityId: frontendIdentityId
    acrLoginServer: acrLoginServer
    targetPort: 3000
    commandOverride: []
    envVars: []
    keyVaultSecretRefs: []
    healthProbePath: '/health'
    minReplicas: frontendMinReplicas
    maxReplicas: frontendMaxReplicas
    customDomains: domainBinding(frontendCustomDomainBinding, frontendHostname, caeName, frontendCertificateName)
    revisionSuffix: revisionSuffix
  }
}

module migrationJob 'modules/container-apps-job-migration.bicep' = {
  name: '${guardedPrefix}-azco-resume-migrate'
  params: {
    name: '${guardedPrefix}-migrate'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    workloadProfileName: workloadProfileName
    imageReference: '${acrLoginServer}/noetva/backend@${migrateImageDigest}'
    managedIdentityId: migrationIdentityId
    acrLoginServer: acrLoginServer
    envVars: []
    keyVaultSecretRefs: migrateSecretRefs
  }
}

module goldenRestoreJob 'modules/container-apps-job-golden-restore.bicep' = if (isDemo) {
  name: '${guardedPrefix}-azco-resume-golden-restore'
  params: {
    name: '${guardedPrefix}-golden-restore'
    location: location
    tags: tags
    environmentId: containerAppsEnvironment.outputs.environmentId
    workloadProfileName: workloadProfileName
    imageReference: '${acrLoginServer}/noetva/backend@${goldenRestoreImageDigest}'
    managedIdentityId: backendIdentityId
    acrLoginServer: acrLoginServer
    envVars: goldenRestoreEnvVars
    keyVaultSecretRefs: goldenRestoreSecretRefs
  }
}

// PUBLIC-SAFE today (CDD-095 s.17): the CNAME targets the operator publishes
// at Resume step 3. Stored as OS once captured after hibernation.
output frontendFqdn string = frontendApp.outputs.fqdn
output backendFqdn string = backendApp.outputs.fqdn
output environmentDefaultDomain string = containerAppsEnvironment.outputs.environmentDefaultDomain
output frontendHostname string = frontendHostname
output backendHostname string = backendHostname
