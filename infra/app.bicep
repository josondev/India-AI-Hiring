@description('Azure region used by the app and scheduled jobs.')
param location string = 'centralindia'

@description('Globally unique registry login server from the base deployment.')
param registryServer string

@description('Container image tag already pushed to the registry.')
param imageTag string

@description('Container Apps managed environment resource ID.')
param containerEnvironmentId string

@description('User-assigned identity resource ID with Key Vault and ACR access.')
param appIdentityId string

@description('Key Vault name created by the base deployment.')
param vaultName string

@description('Container App name.')
param appName string = 'dellivery-api'

var vaultUri = 'https://${vaultName}.${environment().suffixes.keyvaultDns}'
var apiImage = '${registryServer}/dellivery-api:${imageTag}'
var opsImage = '${registryServer}/dellivery-ops:${imageTag}'
var keyVaultSecrets = [
  {
    name: 'database-url'
    keyVaultUrl: '${vaultUri}/secrets/database-url'
    identity: appIdentityId
  }
  {
    name: 'tms-key-encryption-key'
    keyVaultUrl: '${vaultUri}/secrets/tms-key-encryption-key'
    identity: appIdentityId
  }
  {
    name: 'chat-link-signing-key'
    keyVaultUrl: '${vaultUri}/secrets/chat-link-signing-key'
    identity: appIdentityId
  }
  {
    name: 'ops-username'
    keyVaultUrl: '${vaultUri}/secrets/ops-username'
    identity: appIdentityId
  }
  {
    name: 'ops-password'
    keyVaultUrl: '${vaultUri}/secrets/ops-password'
    identity: appIdentityId
  }
  {
    name: 'reflex-secret-key'
    keyVaultUrl: '${vaultUri}/secrets/reflex-secret-key'
    identity: appIdentityId
  }
]

var sharedJobConfiguration = {
  registries: [
    {
      server: registryServer
      identity: appIdentityId
    }
  ]
  secrets: [
    {
      name: 'database-url'
      keyVaultUrl: '${vaultUri}/secrets/database-url'
      identity: appIdentityId
    }
  ]
}

resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: appName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${appIdentityId}': {}
    }
  }
  properties: {
    managedEnvironmentId: containerEnvironmentId
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
      registries: [
        {
          server: registryServer
          identity: appIdentityId
        }
      ]
      secrets: keyVaultSecrets
    }
    template: {
      containers: [
        {
          name: 'api'
          image: apiImage
          resources: {
            cpu: any('0.25')
            memory: '0.5Gi'
          }
          env: [
            {
              name: 'DATABASE_URL'
              secretRef: 'database-url'
            }
            {
              name: 'TMS_KEY_ENCRYPTION_KEY'
              secretRef: 'tms-key-encryption-key'
            }
            {
              name: 'CHAT_LINK_SIGNING_KEY'
              secretRef: 'chat-link-signing-key'
            }
            {
              name: 'OPS_USERNAME'
              secretRef: 'ops-username'
            }
            {
              name: 'OPS_PASSWORD'
              secretRef: 'ops-password'
            }
            {
              name: 'TMS_API_BASE_URL'
              value: 'https://d2fx6o52qv8n2b.cloudfront.net'
            }
            {
              name: 'ENABLE_EVAL_ENDPOINTS'
              value: 'true'
            }
          ]
          probes: [
            {
              type: 'Readiness'
              httpGet: {
                path: '/healthz'
                port: 8000
                scheme: 'HTTP'
              }
              initialDelaySeconds: 5
              periodSeconds: 15
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
}

resource opsFrontend 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'dellivery-ops'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${appIdentityId}': {}
    }
  }
  properties: {
    managedEnvironmentId: containerEnvironmentId
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 3000
        transport: 'auto'
        allowInsecure: false
      }
      registries: [
        {
          server: registryServer
          identity: appIdentityId
        }
      ]
      secrets: [
        {
          name: 'ops-username'
          keyVaultUrl: '${vaultUri}/secrets/ops-username'
          identity: appIdentityId
        }
        {
          name: 'ops-password'
          keyVaultUrl: '${vaultUri}/secrets/ops-password'
          identity: appIdentityId
        }
        {
          name: 'reflex-secret-key'
          keyVaultUrl: '${vaultUri}/secrets/reflex-secret-key'
          identity: appIdentityId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'ops'
          image: opsImage
          resources: {
            cpu: any('0.25')
            memory: '0.5Gi'
          }
          env: [
            {
              name: 'DELLIVERY_API_URL'
              value: 'https://${api.properties.configuration.ingress.fqdn}'
            }
            {
              name: 'OPS_USERNAME'
              secretRef: 'ops-username'
            }
            {
              name: 'OPS_PASSWORD'
              secretRef: 'ops-password'
            }
            {
              name: 'REFLEX_SECRET_KEY'
              secretRef: 'reflex-secret-key'
            }
          ]
          probes: [
            {
              type: 'Readiness'
              httpGet: {
                path: '/'
                port: 3000
                scheme: 'HTTP'
              }
              initialDelaySeconds: 30
              periodSeconds: 30
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
}

resource ndrPoller 'Microsoft.App/jobs@2024-03-01' = {
  name: 'dellivery-ndr-poller'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${appIdentityId}': {}
    }
  }
  properties: {
    environmentId: containerEnvironmentId
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: {
        cronExpression: '*/30 * * * *'
        parallelism: 1
        replicaCompletionCount: 1
      }
      replicaRetryLimit: 1
      replicaTimeout: 300
      registries: sharedJobConfiguration.registries
      secrets: concat(
        sharedJobConfiguration.secrets,
        [
          {
            name: 'tms-api-key'
            keyVaultUrl: '${vaultUri}/secrets/tms-api-key'
            identity: appIdentityId
          }
          {
            name: 'tms-key-encryption-key'
            keyVaultUrl: '${vaultUri}/secrets/tms-key-encryption-key'
            identity: appIdentityId
          }
        ]
      )
    }
    template: {
      containers: [
        {
          name: 'ndr-poller'
          image: apiImage
          command: [
            'python'
            'ndr_poller.py'
          ]
          resources: {
            cpu: any('0.25')
            memory: '0.5Gi'
          }
          env: [
            {
              name: 'DATABASE_URL'
              secretRef: 'database-url'
            }
            {
              name: 'TMS_API_KEY'
              secretRef: 'tms-api-key'
            }
            {
              name: 'TMS_KEY_ENCRYPTION_KEY'
              secretRef: 'tms-key-encryption-key'
            }
            {
              name: 'TMS_API_BASE_URL'
              value: 'https://d2fx6o52qv8n2b.cloudfront.net'
            }
          ]
        }
      ]
    }
  }
}

resource reminderWorker 'Microsoft.App/jobs@2024-03-01' = {
  name: 'dellivery-reminders'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${appIdentityId}': {}
    }
  }
  properties: {
    environmentId: containerEnvironmentId
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: {
        cronExpression: '*/30 * * * *'
        parallelism: 1
        replicaCompletionCount: 1
      }
      replicaRetryLimit: 1
      replicaTimeout: 300
      registries: sharedJobConfiguration.registries
      secrets: sharedJobConfiguration.secrets
    }
    template: {
      containers: [
        {
          name: 'reminders'
          image: apiImage
          command: [
            'python'
            'reminder_worker.py'
          ]
          resources: {
            cpu: any('0.25')
            memory: '0.5Gi'
          }
          env: [
            {
              name: 'DATABASE_URL'
              secretRef: 'database-url'
            }
          ]
        }
      ]
    }
  }
}

output appName string = api.name
output appFqdn string = api.properties.configuration.ingress.fqdn
output opsFrontendName string = opsFrontend.name
output opsFrontendFqdn string = opsFrontend.properties.configuration.ingress.fqdn
