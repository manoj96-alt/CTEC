// Assigns one role to one principal at the resource-group scope this module
// is deployed into (CDD-095 section 10.3). Kept as its own tiny module so the
// assignment name (a guid()) is resolvable from plain parameters across
// scopes (the BCP120 constraint noted in modules/role-assignments.bicep).
metadata description = 'Assigns one role at one resource-group scope'

@description('Principal ID of the managed identity')
param principalId string

@description('Full resource ID of the role definition to assign')
param roleDefinitionId string

resource assignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, principalId, roleDefinitionId)
  properties: {
    roleDefinitionId: roleDefinitionId
    principalId: principalId
    principalType: 'ServicePrincipal'
  }
}
