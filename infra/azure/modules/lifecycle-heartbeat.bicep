// Per-environment restart-monitor heartbeat (CDD-095 section 16; A-10, B-07,
// F-06). Deployed into rg-noetva-lifecycle.
//   * one Log Analytics workspace + custom table, isolated from app logs;
//   * one DIRECT-ingestion DCR per environment whose transformation STAMPS
//     Environment itself -- any client-supplied value is discarded, so a Dev
//     writer cannot produce a Demo heartbeat;
//   * id-lifecycle-<env> may write ONLY through its own DCR;
//   * per environment: "no successful heartbeat in 13 h" and
//     "OUTCOME_UNKNOWN reported" log search alerts to the operator group.
// Detection and delivery timings are operating expectations, not guaranteed
// bounds. Signal, delivery and cost are RUNTIME-UNPROVEN until V4.
metadata description = 'AZCO per-environment monitor heartbeat with environment-stamping DCRs'

param namePrefix string
param location string
param tags object

@description('Per environment: {env, lifecyclePrincipalId}')
param environmentWriters array

@description('Operator alert recipient (OPERATIONALLY-SENSITIVE; supplied at deploy time, never committed)')
param alertEmail string

var monitoringMetricsPublisherRoleId = '3913510d-42f4-4e42-8a64-420c390055eb'
var tableName = 'NoetvaLifecycleHeartbeat_CL'
var streamName = 'Custom-NoetvaHeartbeat'
var columns = [
  { name: 'TimeGenerated', type: 'datetime' }
  { name: 'RunId', type: 'string' }
  { name: 'Outcome', type: 'string' }
  { name: 'PgState', type: 'string' }
  { name: 'LifecycleState', type: 'string' }
  { name: 'OwnershipCondition', type: 'string' }
  { name: 'Environment', type: 'string' }
]

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${namePrefix}-log'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource table 'Microsoft.OperationalInsights/workspaces/tables@2022-10-01' = {
  parent: workspace
  name: tableName
  properties: {
    schema: { name: tableName, columns: columns }
    retentionInDays: 30
  }
}

resource dcr 'Microsoft.Insights/dataCollectionRules@2023-03-11' = [for w in environmentWriters: {
  name: 'dcr-noetva-heartbeat-${w.env}'
  location: location
  tags: tags
  kind: 'Direct'
  properties: {
    streamDeclarations: {
      '${streamName}': { columns: filter(columns, c => c.name != 'Environment') }
    }
    destinations: {
      logAnalytics: [ { name: 'heartbeat', workspaceResourceId: workspace.id } ]
    }
    dataFlows: [
      {
        streams: [streamName]
        destinations: ['heartbeat']
        // The environment is stamped HERE; the writer cannot choose it.
        transformKql: 'source | project TimeGenerated, RunId, Outcome, PgState, LifecycleState, OwnershipCondition, Environment = "${w.env}"'
        outputStream: 'Custom-${tableName}'
      }
    ]
  }
  dependsOn: [table]
}]

resource publisher 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (w, i) in environmentWriters: {
  scope: dcr[i]
  name: guid(dcr[i].id, w.lifecyclePrincipalId, monitoringMetricsPublisherRoleId)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', monitoringMetricsPublisherRoleId)
    principalId: w.lifecyclePrincipalId
    principalType: 'ServicePrincipal'
  }
}]

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: '${namePrefix}-ag'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'noetvaLcOps'
    enabled: true
    emailReceivers: [ { name: 'operator', emailAddress: alertEmail, useCommonAlertSchema: true } ]
  }
}

resource missingHeartbeat 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = [for w in environmentWriters: {
  name: 'alert-noetva-heartbeat-missing-${w.env}'
  location: location
  tags: tags
  properties: {
    displayName: 'Noetva ${w.env}: restart monitor heartbeat missing for 13 h'
    severity: 1
    enabled: true
    scopes: [workspace.id]
    evaluationFrequency: 'PT1H'
    windowSize: 'PT13H'
    criteria: {
      allOf: [
        {
          query: '${tableName} | where Environment == "${w.env}" and Outcome in ("OK", "ACTION_TAKEN")'
          timeAggregation: 'Count'
          operator: 'LessThan'
          threshold: 1
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    autoMitigate: true
    actions: { actionGroups: [actionGroup.id] }
  }
}]

resource outcomeUnknown 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = [for w in environmentWriters: {
  name: 'alert-noetva-outcome-unknown-${w.env}'
  location: location
  tags: tags
  properties: {
    displayName: 'Noetva ${w.env}: mutation outcome unknown (reconciliation required)'
    severity: 1
    enabled: true
    scopes: [workspace.id]
    evaluationFrequency: 'PT1H'
    windowSize: 'PT3H'
    criteria: {
      allOf: [
        {
          query: '${tableName} | where Environment == "${w.env}" and OwnershipCondition == "OUTCOME_UNKNOWN"'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    autoMitigate: true
    actions: { actionGroups: [actionGroup.id] }
  }
}]

// AZCO-I3 (CDD-097 s.10.1): a Hibernate/Resume past its 24 h deadline while no workflow
// runs (posted by the restart monitor as Outcome DEADLINE_EXCEEDED) alerts the operator.
resource deadlineExceeded 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = [for w in environmentWriters: {
  name: 'alert-noetva-deadline-exceeded-${w.env}'
  location: location
  tags: tags
  properties: {
    displayName: 'Noetva ${w.env}: Hibernate/Resume operation deadline exceeded (containment / operator action)'
    severity: 1
    enabled: true
    scopes: [workspace.id]
    evaluationFrequency: 'PT1H'
    windowSize: 'PT6H'
    criteria: {
      allOf: [
        {
          query: '${tableName} | where Environment == "${w.env}" and Outcome == "DEADLINE_EXCEEDED"'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    autoMitigate: true
    actions: { actionGroups: [actionGroup.id] }
  }
}]

// Logs Ingestion URL per environment, for the GitHub *secret*
// NOETVA_HEARTBEAT_INGEST_URL (OPERATIONALLY-SENSITIVE: never committed).
output ingestUrls array = [for (w, i) in environmentWriters: '${dcr[i].properties.endpoints.logsIngestion}/dataCollectionRules/${dcr[i].properties.immutableId}/streams/${streamName}?api-version=2023-01-01']
output workspaceId string = workspace.id
