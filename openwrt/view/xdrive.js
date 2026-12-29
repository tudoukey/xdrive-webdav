'use strict';
'require view';
return view.extend({
	render: function() {
		var f = E('iframe', {
			'src': '/cgi-bin/xdrive',
			'style': 'width:100%;height:80vh;border:0;border-radius:16px'
		});
		return E('div', { 'class': 'cbi-map' }, [ f ]);
	},
	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
