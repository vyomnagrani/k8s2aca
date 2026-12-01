param location string
param environmentId string

@secure()
param secretValues object

var model = loadJsonContent('./__MODEL__')
var workloadSecrets = [for binding in model.secretBindings: {
  name: binding.name
  value: secretValues[binding.parameter]
}]

resource workload '__TYPE__@2025-01-01' = {
  name: model.name
  location: location
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: union(model.properties.configuration, {
      secrets: workloadSecrets
    })
    template: model.properties.template
  }
}

output id string = workload.id
