// Read-only database verification Job (CDD-095 section 13). Manual trigger,
// one container, no init containers, no volumes, no probes, no retries. Its
// image, command, args, env, secret bindings and registry identity form the
// protected execution contract enforced by verify-job-policy.bicep (E1) and
// re-checked before/after every execution by the executor (E3/E4). It is
// never started by any deployment: only id-verify-exec-<env> can start it.
metadata description = 'Read-only db-verify Container Apps Job'

param name string
param location string
param tags object
param environmentId string

@description('Dedicated verify image, digest-pinned (registry/repo@sha256:...)')
param imageReference string

param identityId string
param identityClientId string
param acrLoginServer string
param verifyDsnSecretUrl string
param fingerprintKeySecretUrl string
param evidenceAccountUrl string
param evidenceContainer string

var command = ['python', '/app/verify_readonly.py']
var args = ['--evidence-sink', 'blob']

resource job 'Microsoft.App/jobs@2024-03-01' = {
  name: name
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 900
      replicaRetryLimit: 0
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [
        { server: acrLoginServer, identity: identityId }
      ]
      secrets: [
        { name: 'verify-dsn', keyVaultUrl: verifyDsnSecretUrl, identity: identityId }
        { name: 'fingerprint-key', keyVaultUrl: fingerprintKeySecretUrl, identity: identityId }
      ]
    }
    template: {
      containers: [
        {
          name: 'db-verify'
          image: imageReference
          command: command
          args: args
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'NOETVA_VERIFY_DSN', secretRef: 'verify-dsn' }
            { name: 'NOETVA_VERIFY_FINGERPRINT_KEY', secretRef: 'fingerprint-key' }
            { name: 'NOETVA_VERIFY_IDENTITY_CLIENT_ID', value: identityClientId }
            { name: 'NOETVA_VERIFY_EVIDENCE_ACCOUNT_URL', value: evidenceAccountUrl }
            { name: 'NOETVA_VERIFY_EVIDENCE_CONTAINER', value: evidenceContainer }
          ]
        }
      ]
    }
  }
}

output jobId string = job.id
output jobName string = job.name
output commandJson string = string([command])
output argsJson string = string([args])
