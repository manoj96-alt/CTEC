// Protected execution contract for the db-verify job (CDD-095 section 13.5
// E1, H-12). Subscription-scope: one shared policy definition plus one Deny
// assignment per environment, matching ONLY the exact job name
// noetva-<env>-eus2-db-verify. Deployed by the operator at RT-5a (after the
// verify image digest exists, before the job PUT at RT-5b).
//
// Enforced at PUT time (aliases verified against Microsoft.App/jobs):
//   trigger type; exactly one container; image digest; exact command/args;
//   exact env set (plain name=value pairs and secret-backed name=secretRef
//   pairs); exactly two Key Vault-backed secrets with exact URL + identity
//   and no inline value; exactly one registry with exact server + identity;
//   no init containers, volumes or volume mounts.
// NOT enforceable by Azure Policy (no alias exists): the job's attached
// managed-identity set. That is covered by prerequisite P-1 (RBAC on who can
// write the job) and the executor's pre/post checks -- CDD-095 section 13.5.
// Whether the array-equality expressions below behave as intended is
// RUNTIME-UNPROVEN until the V4 deny test; V4 STOPs if they do not.
targetScope = 'subscription'

metadata description = 'Deny policy pinning the db-verify job execution contract'

@allowed(['dev', 'demo'])
param environmentName string

@description('Digest-pinned verify image (registry/repo@sha256:...)')
param verifyImageReference string

@description('Lifecycle storage account holding verify-evidence-<env>')
param evidenceStorageAccountName string

@allowed(['Deny', 'Audit'])
param effect string = 'Deny'

var namePrefix = 'noetva-${environmentName}-eus2'
var rgName = 'rg-noetva-${environmentName}'
var jobName = '${namePrefix}-db-verify'

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  scope: resourceGroup(rgName)
  name: '${namePrefix}-kv'
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  scope: resourceGroup(rgName)
  name: replace('${namePrefix}acr', '-', '')
}

resource idDbVerify 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  scope: resourceGroup(rgName)
  name: '${namePrefix}-id-dbverify'
}

var identityIdLower = toLower(idDbVerify.id)
var envPlainPairs = [
  'NOETVA_VERIFY_IDENTITY_CLIENT_ID=${idDbVerify.properties.clientId}'
  'NOETVA_VERIFY_EVIDENCE_ACCOUNT_URL=https://${evidenceStorageAccountName}.blob.${environment().suffixes.storage}'
  'NOETVA_VERIFY_EVIDENCE_CONTAINER=verify-evidence-${environmentName}'
]
var envSecretPairs = [
  'NOETVA_VERIFY_DSN=verify-dsn'
  'NOETVA_VERIFY_FINGERPRINT_KEY=fingerprint-key'
]
var secretTriples = [
  'verify-dsn|${kv.properties.vaultUri}secrets/ctec-verify-database-url|${identityIdLower}'
  'fingerprint-key|${kv.properties.vaultUri}secrets/ctec-verify-fingerprint-key|${identityIdLower}'
]
var registryPairs = [
  '${acr.properties.loginServer}|${identityIdLower}'
]

resource definition 'Microsoft.Authorization/policyDefinitions@2023-04-01' = {
  name: guid(subscription().id, 'noetva-azco-db-verify-execution-contract')
  properties: {
    displayName: 'Noetva AZCO: pin the db-verify job execution contract'
    description: 'Denies any create/update of the named db-verify job that deviates from its pinned image, command, args, env, secrets, registry or that adds init containers or volumes (CDD-095 13.5 E1).'
    policyType: 'Custom'
    mode: 'Indexed'
    parameters: {
      jobName: { type: 'String' }
      imageReference: { type: 'String' }
      commandJson: { type: 'String' }
      argsJson: { type: 'String' }
      envPlainPairs: { type: 'Array' }
      envSecretPairs: { type: 'Array' }
      secretTriples: { type: 'Array' }
      registryPairs: { type: 'Array' }
      effect: { type: 'String', allowedValues: ['Deny', 'Audit'] }
    }
    policyRule: {
      if: {
        allOf: [
          { field: 'type', equals: 'Microsoft.App/jobs' }
          { field: 'name', equals: '[parameters(\'jobName\')]' }
          {
            anyOf: [
              { field: 'Microsoft.App/jobs/configuration.triggerType', notEquals: 'Manual' }
              { count: { field: 'Microsoft.App/jobs/template.containers[*]' }, notEquals: 1 }
              {
                count: {
                  field: 'Microsoft.App/jobs/template.containers[*]'
                  where: { field: 'Microsoft.App/jobs/template.containers[*].image', notEquals: '[parameters(\'imageReference\')]' }
                }
                greater: 0
              }
              { value: '[string(field(\'Microsoft.App/jobs/template.containers[*].command\'))]', notEquals: '[parameters(\'commandJson\')]' }
              { value: '[string(field(\'Microsoft.App/jobs/template.containers[*].args\'))]', notEquals: '[parameters(\'argsJson\')]' }
              { count: { field: 'Microsoft.App/jobs/template.initContainers[*]' }, greater: 0 }
              { count: { field: 'Microsoft.App/jobs/template.volumes[*]' }, greater: 0 }
              { count: { field: 'Microsoft.App/jobs/template.containers[*].volumeMounts[*]' }, greater: 0 }
              {
                count: { field: 'Microsoft.App/jobs/template.containers[*].env[*]' }
                notEquals: '[add(length(parameters(\'envPlainPairs\')), length(parameters(\'envSecretPairs\')))]'
              }
              {
                count: {
                  field: 'Microsoft.App/jobs/template.containers[*].env[*]'
                  where: {
                    allOf: [
                      { field: 'Microsoft.App/jobs/template.containers[*].env[*].secretRef', exists: false }
                      {
                        value: '[concat(current(\'Microsoft.App/jobs/template.containers[*].env[*].name\'), \'=\', string(current(\'Microsoft.App/jobs/template.containers[*].env[*].value\')))]'
                        notIn: '[parameters(\'envPlainPairs\')]'
                      }
                    ]
                  }
                }
                greater: 0
              }
              {
                count: {
                  field: 'Microsoft.App/jobs/template.containers[*].env[*]'
                  where: {
                    allOf: [
                      { field: 'Microsoft.App/jobs/template.containers[*].env[*].secretRef', exists: true }
                      {
                        value: '[concat(current(\'Microsoft.App/jobs/template.containers[*].env[*].name\'), \'=\', current(\'Microsoft.App/jobs/template.containers[*].env[*].secretRef\'))]'
                        notIn: '[parameters(\'envSecretPairs\')]'
                      }
                    ]
                  }
                }
                greater: 0
              }
              { count: { field: 'Microsoft.App/jobs/configuration.secrets[*]' }, notEquals: '[length(parameters(\'secretTriples\'))]' }
              {
                count: {
                  field: 'Microsoft.App/jobs/configuration.secrets[*]'
                  where: {
                    anyOf: [
                      { field: 'Microsoft.App/jobs/configuration.secrets[*].value', exists: true }
                      {
                        value: '[concat(current(\'Microsoft.App/jobs/configuration.secrets[*].name\'), \'|\', current(\'Microsoft.App/jobs/configuration.secrets[*].keyVaultUrl\'), \'|\', toLower(current(\'Microsoft.App/jobs/configuration.secrets[*].identity\')))]'
                        notIn: '[parameters(\'secretTriples\')]'
                      }
                    ]
                  }
                }
                greater: 0
              }
              { count: { field: 'Microsoft.App/jobs/configuration.registries[*]' }, notEquals: 1 }
              {
                count: {
                  field: 'Microsoft.App/jobs/configuration.registries[*]'
                  where: {
                    value: '[concat(current(\'Microsoft.App/jobs/configuration.registries[*].server\'), \'|\', toLower(current(\'Microsoft.App/jobs/configuration.registries[*].identity\')))]'
                    notIn: '[parameters(\'registryPairs\')]'
                  }
                }
                greater: 0
              }
            ]
          }
        ]
      }
      then: { effect: '[parameters(\'effect\')]' }
    }
  }
}

resource assignment 'Microsoft.Authorization/policyAssignments@2024-04-01' = {
  name: take('azco-db-verify-${environmentName}', 64)
  properties: {
    displayName: 'Noetva AZCO db-verify execution contract (${environmentName})'
    policyDefinitionId: definition.id
    enforcementMode: 'Default'
    parameters: {
      jobName: { value: jobName }
      imageReference: { value: verifyImageReference }
      commandJson: { value: string([['python', '/app/verify_readonly.py']]) }
      argsJson: { value: string([['--evidence-sink', 'blob']]) }
      envPlainPairs: { value: envPlainPairs }
      envSecretPairs: { value: envSecretPairs }
      secretTriples: { value: secretTriples }
      registryPairs: { value: registryPairs }
      effect: { value: effect }
    }
  }
}

output policyAssignmentId string = assignment.id
