targetScope = 'resourceGroup'

param location string = resourceGroup().location

@minLength(1)
@maxLength(40)
param environmentName string = 'aca-${uniqueString(resourceGroup().id)}'

@description('Required acknowledgement after reviewing assessment, security, cost and runtime behavior.')
@allowed([true])
param migrationReviewed bool

@secure()
@description('Required secret tokens listed in assessment.json. Prefer Key Vault references for production.')
param secretValues object = {}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${environmentName}-logs'
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    workspaceCapping: {
      dailyQuotaGb: 1
    }
  }
}

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = {
  name: environmentName
  location: location
  tags: {
    migrationReviewed: string(migrationReviewed)
  }
  properties: {
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace.properties.customerId
        sharedKey: workspace.listKeys().primarySharedKey
      }
    }
  }
}

output environmentId string = environment.id
