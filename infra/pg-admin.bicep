// An Entra administrator on the Postgres server. A module so that the object id,
// which a new managed identity only has once it exists, can name the resource.
param server string
param objectId string
param principalName string
@allowed(['ServicePrincipal', 'User', 'Group'])
param principalType string

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' existing = {
  name: server
}

resource admin 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: postgres
  name: objectId
  properties: {
    principalName: principalName
    principalType: principalType
    tenantId: subscription().tenantId
  }
}
