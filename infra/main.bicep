// stop-switch on Azure.
//
//   Foundry account (AIServices) + project, two model deployments from
//     different vendors, both on the EU Data Zone: the screener and the observer
//   Postgres flexible server, Entra sign-in only: the switch, the cases and the
//     one output table, with the gate's trigger
//   Container App behind Easy Auth (Entra): the service and the Stop button
//   An alert to the named duty owner whenever the switch trips
//
// No keys anywhere: the app signs in to Foundry and Postgres with its managed
// identity, and Foundry's key auth is switched off.

targetScope = 'resourceGroup'

@description('Region. Sweden Central has both default models on DataZoneStandard.')
param location string = 'swedencentral'

@description('Short prefix for resource names: lowercase letters and digits.')
@maxLength(12)
param prefix string = 'stopsw'

@description('Container image for the app. deploy.sh builds it into the registry and passes it.')
param image string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('The named duty owner: receives the alert when the switch trips.')
param ownerEmail string

@description('Display name of the duty owner, written into each incident.')
param ownerName string

@description('Entra app registration (client) id that Easy Auth validates tokens for.')
param authClientId string

@secure()
@description('Client secret for that app registration, for browser sign-in to the console.')
param authClientSecret string

@description('UPNs allowed to press Stop and to restart, comma separated.')
param operators string

@description('Object id of an operator who can also reach Postgres directly: the stop that works when the app is down.')
param operatorObjectId string

@description('That operator\'s UPN, as Postgres knows them.')
param operatorUpn string

param systemName string = 'CV screener'
param providerContact string = 'the provider\'s incident contact'
param authorityContact string = 'the market surveillance authority\'s reporting channel'

// The screener and the observer come from different vendors, so they are less
// likely to share a blind spot. DataZoneStandard keeps processing in the EU.
param screenerModel object = {
  name: 'gpt-5.4-mini'
  version: '2026-03-17'
  format: 'OpenAI'
  sku: 'DataZoneStandard'
  capacity: 50
}
param observerModel object = {
  name: 'mistral-medium-3-5'
  version: '1'
  format: 'Mistral AI'
  sku: 'DataZoneStandard'
  capacity: 50
}

var suffix = uniqueString(resourceGroup().id)
var names = {
  identity: '${prefix}-id'
  logs: '${prefix}-logs-${suffix}'
  registry: '${prefix}acr${suffix}'
  foundry: '${prefix}-foundry-${suffix}'
  project: 'stop-switch'
  postgres: '${prefix}-pg-${suffix}'
  env: '${prefix}-env'
  app: '${prefix}-app'
}

// ------------------------------------------------------------------ identity

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.identity
  location: location
}

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: names.logs
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 180 // Article 26(6): at least six months of logs
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: names.registry
  location: location
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identity.id, 'acrpull')
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ------------------------------------------------------------------- Foundry

resource foundry 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: names.foundry
  location: location
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    allowProjectManagement: true
    customSubDomainName: names.foundry
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: foundry
  name: names.project
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: 'Stop switch'
    description: 'A CV screener, its observer, and the switch that suspends them.'
  }
}

resource screener 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundry
  name: 'screener'
  sku: { name: screenerModel.sku, capacity: screenerModel.capacity }
  properties: {
    model: { format: screenerModel.format, name: screenerModel.name, version: screenerModel.version }
  }
}

// Deployments on one account have to be created one at a time.
resource observer 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundry
  name: 'observer'
  dependsOn: [screener]
  sku: { name: observerModel.sku, capacity: observerModel.capacity }
  properties: {
    model: { format: observerModel.format, name: observerModel.name, version: observerModel.version }
  }
}

// Cognitive Services User: call any model deployed on the account.
resource foundryUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, identity.id, 'cogsvcuser')
  scope: foundry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'a97b65f3-24c7-4388-baec-2e87135dc908')
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ------------------------------------------------------------------ Postgres

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: names.postgres
  location: location
  sku: { name: 'Standard_B1ms', tier: 'Burstable' }
  properties: {
    version: '16'
    storage: { storageSizeGB: 32 }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: 'Disabled' }
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'
      tenantId: subscription().tenantId
    }
  }
}

resource db 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgres
  name: 'stopswitch'
}

resource allowAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: postgres
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

module pgAppAdmin 'pg-admin.bicep' = {
  name: 'pg-admin-app'
  dependsOn: [db, allowAzure]
  params: {
    server: postgres.name
    objectId: identity.properties.principalId
    principalName: identity.name
    principalType: 'ServicePrincipal'
  }
}

// The server takes one administrator change at a time.
module pgOperatorAdmin 'pg-admin.bicep' = {
  name: 'pg-admin-operator'
  dependsOn: [pgAppAdmin]
  params: {
    server: postgres.name
    objectId: operatorObjectId
    principalName: operatorUpn
    principalType: 'User'
  }
}

// --------------------------------------------------------------------- app

resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: names.env
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: names.app
  location: location
  dependsOn: [acrPull, foundryUser, pgAppAdmin]
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: env.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8000, transport: 'auto' }
      registries: [{ server: registry.properties.loginServer, identity: identity.id }]
      secrets: [{ name: 'microsoft-provider-authentication-secret', value: authClientSecret }]
    }
    template: {
      containers: [
        {
          name: 'stop-switch'
          image: image
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
            { name: 'FOUNDRY_ENDPOINT', value: 'https://${names.foundry}.openai.azure.com' }
            { name: 'SCREENER_DEPLOYMENT', value: screener.name }
            { name: 'OBSERVER_DEPLOYMENT', value: observer.name }
            { name: 'STOPSWITCH_PG_DSN', value: 'host=${postgres.properties.fullyQualifiedDomainName} dbname=${db.name} user=${identity.name} sslmode=require' }
            { name: 'STOPSWITCH_AUTH', value: 'easyauth' }
            { name: 'STOPSWITCH_OPERATORS', value: operators }
            { name: 'STOPSWITCH_OWNER', value: '${ownerName} <${ownerEmail}>' }
            { name: 'STOPSWITCH_SYSTEM_NAME', value: systemName }
            { name: 'STOPSWITCH_PROVIDER_CONTACT', value: providerContact }
            { name: 'STOPSWITCH_AUTHORITY_CONTACT', value: authorityContact }
          ]
          probes: [
            { type: 'Liveness', httpGet: { path: '/healthz', port: 8000 } }
          ]
        }
      ]
      // Always one warm replica: the Stop button should never wait on a cold start.
      scale: { minReplicas: 1, maxReplicas: 1 }
    }
  }
}

// Easy Auth: every request is signed in with Entra before it reaches the app,
// and the app reads who it was from X-MS-CLIENT-PRINCIPAL-NAME.
resource auth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = {
  parent: app
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
      excludedPaths: ['/healthz']
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: authClientId
          clientSecretSettingName: 'microsoft-provider-authentication-secret'
          openIdIssuer: '${environment().authentication.loginEndpoint}${subscription().tenantId}/v2.0'
        }
        validation: {
          allowedAudiences: ['api://${authClientId}']
        }
      }
    }
  }
}

// ------------------------------------------------------------------- alerts

resource owner 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: '${prefix}-duty-owner'
  location: 'global'
  properties: {
    groupShortName: 'stopswitch'
    enabled: true
    emailReceivers: [{ name: 'duty-owner', emailAddress: ownerEmail, useCommonAlertSchema: true }]
  }
}

resource tripped 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: '${prefix}-switch-tripped'
  location: location
  dependsOn: [app]
  properties: {
    displayName: 'Stop switch: the high-risk system was suspended'
    description: 'Article 26(5): send both reports from the incident on the console, to the provider or distributor and to the market surveillance authority.'
    severity: 1
    enabled: true
    scopes: [logs.id]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT5M'
    criteria: {
      allOf: [
        {
          query: 'ContainerAppConsoleLogs_CL | where ContainerAppName_s == "${names.app}" | where Log_s has "STOPSWITCH_PAUSED"'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    actions: { actionGroups: [owner.id] }
  }
}

output appUrl string = 'https://${app.properties.configuration.ingress.fqdn}'
output appFqdn string = app.properties.configuration.ingress.fqdn
output registry string = registry.name
output registryServer string = registry.properties.loginServer
output postgresHost string = postgres.properties.fullyQualifiedDomainName
output postgresServer string = postgres.name
output foundryEndpoint string = 'https://${names.foundry}.openai.azure.com'
output foundryProject string = project.name
