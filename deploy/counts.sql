select 'tenant', count(*)::text from tenant
union all select 'application', count(*)::text from application
union all select 'device', count(*)::text from device
union all select 'device_profile', count(*)::text from device_profile
union all select 'gateway', count(*)::text from gateway
union all select 'api_key', count(*)::text from api_key
union all select 'user', count(*)::text from "user";
