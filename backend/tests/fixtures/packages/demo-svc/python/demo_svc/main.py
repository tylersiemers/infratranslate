# Synthetic NSO service code for InfraTranslate tests. It is parsed, never run.
import ncs
from ncs.application import Service


class ServiceCallbacks(Service):
    @Service.create
    def cb_create(self, tctx, root, service, proplist):
        vars = ncs.template.Variables()
        vars.add('INT_TYPE', 'GigabitEthernet')
        vars.add('INT_ID', service.bundle_ethernet.id)
        vars.add('DIRECTION', "Input")
        vars.add('POLICY', None)
        vars.add('MASK', self.prefix_to_mask(24))
        template = ncs.template.Template(service)
        template.apply('demo-interface', vars)
        template.apply('demo-bgp', vars)

        for nbr in service.neighbor:
            nvars = ncs.template.Variables()
            nvars.add('PEER', nbr.address)
            template.apply('demo-peer', nvars)

    def prefix_to_mask(self, n):
        return n
