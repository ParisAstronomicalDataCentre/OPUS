/*!
 * Copyright (c) 2018 by Mathieu Servillat
 * Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
 */

(function($) {
    "use strict";

    var server_url;
    var server_endpoint;
    var client_endpoint;
    var scim_endpoint;
    var jobnames = [];
    var account_names = {};  // user name of each account row (label account_N)

    function esc(text) {
        // escape text put in HTML
        return $('<div>').text(text == null ? '' : String(text)).html();
    }

    function role_line(prefix, role) {
        // one checked role, can be unchecked
        var label = (role == 'all') ? 'all <small class="text-body-secondary">(every job)</small>' : esc(role);
        return '\
            <div class="form-check text-start role-line">\
                <input class="form-check-input role-check" type="checkbox" value="' + esc(role) + '" id="role_' + prefix + '_' + esc(role) + '" checked>\
                <label class="form-check-label" for="role_' + prefix + '_' + esc(role) + '">' + label + '</label>\
            </div>';
    }

    function roles_widget(prefix, roles) {
        // list of the roles (one checked line each) and a dropdown to add new roles
        var lines = '';
        for (var r in roles) {
            lines += role_line(prefix, roles[r]);
        }
        return '\
            <div id="roles_' + prefix + '" class="roles-widget" data-prefix="' + prefix + '">\
                <div class="roles-list">' + lines + '</div>\
                <div class="d-flex gap-1 mt-1">\
                    <div class="dropdown">\
                        <button type="button" class="btn btn-sm btn-outline-secondary dropdown-toggle" data-bs-toggle="dropdown" data-bs-popper-config=\'{"strategy":"fixed"}\' aria-expanded="false" title="Add a role">\
                            <span class="bi bi-plus-lg"></span> Add role\
                        </button>\
                        <ul class="dropdown-menu add-role-menu" style="max-height: 20em; overflow-y: auto;"></ul>\
                    </div>\
                </div>\
            </div>';
    }

    function checked_roles(prefix) {
        // roles checked in the widget, as a comma-separated list
        return $('#roles_' + prefix + ' .role-check:checked').map(function() { return $(this).val(); }).get().join(',');
    }

    function fill_add_role_menu(widget) {
        // roles that are not already in the list
        var present = widget.find('.role-check').map(function() { return $(this).val(); }).get();
        var menu = widget.find('.add-role-menu').empty();
        var choices = ['all'].concat(jobnames).filter(function(r) { return present.indexOf(r) < 0; });
        if (choices.length == 0) {
            menu.append('<li><span class="dropdown-item-text text-body-secondary">No other role</span></li>');
        }
        for (var c in choices) {
            var label = (choices[c] == 'all') ? 'all <small class="text-body-secondary">(every job)</small>' : esc(choices[c]);
            menu.append('<li><a class="dropdown-item add-role" href="#" data-role="' + esc(choices[c]) + '">' + label + '</a></li>');
        }
    }

    function get_jobnames() {
        // Get jobnames from server
        $('#loading').show();
        $.ajax({
            url : server_url + '/jdl',
            cache : false,
            type : 'GET',
            dataType: "json",
            success : function(json) {
                $('#loading').hide();
                console.log(json['jobnames']);
                jobnames = json['jobnames'] || [];
                get_users();
            },
            error : function(xhr, status, exception) {
                $('#loading').hide();
                console.log(exception);
            }
        });
    }

    function get_users() {
        //var jobname = $('input[name=name]').val();
        // ajax command to get_users on UWS server
        $('#loading').show();
        $.ajax({
			url : server_url + scim_endpoint + '/Users',
			type : 'GET',
			dataType: "json",
			success : get_users_success,
			error : function(xhr, status, exception) {
                $('#loading').hide();
				console.log(exception);
				global.showMessage('Cannot get users list from server, check admin token', 'danger');
				// $("#messages").append('<div class="fadeOut alert alert-' + category + ' text-center">' + msg + '</div>').delay(2000).fadeOut();
			}
		});
    }

    function get_users_success(json) {
        // Display user list with update button
        $('#loading').hide();
        var users = json['Resources'];
        $('#server_accounts_tbody').empty();
        account_names = {};
        for (var u in users) {
            var user = users[u]
            // one row per account (name + token): several accounts can have the same name
            var user_label = 'account_' + u;
            var roles = (user.roles || '').split(',').filter(function(r) { return r; });
            //console.log(user_label);
            var row = '\
            <tr id="' + user_label + '">\
                <td class="text-center" style="vertical-align: middle;" title="Creation date: ' + user.meta.created + '">\
                    ' + esc(user.userName) + '\
                </td>\
                <td style="vertical-align: middle;">\
                    ' + roles_widget(user_label, roles) + '\
                </td>\
                <td class="text-center" style="vertical-align: middle;">\
                    <div class="input-group input-group-sm">\
                    <input class="form-control font-monospace" id="token_' + user_label + '" name="token_' + user_label + '" type="text" value="' + esc(user.token) + '" title="' + esc(user.token) + '"/>\
                    <input class="form-control" id="current_token_' + user_label + '" name="token_' + user_label + '" type="text" value="' + esc(user.token) + '" style="display:none"/>\
                        <div class="input-group-btn">\
                            <button id="button_token_' + user_label + '" type="button" class="token btn btn-sm btn-outline-secondary">\
                                <span class="bi bi-send-fill"></span>\
                                <span class="d-none d-lg-inline"></span>\
                            </button>\
                        </div>\
                    </div>\
                </td>\
                <td class="text-center" style="vertical-align: middle;">\
                    <input id="active_' + user_label + '" name="active_' + user_label + '" type="checkbox" class="form-check-input" title="Uncheck to deactivate the account (refused by the server)"' + (user.active === false ? '' : ' checked') + '/>\
                </td>\
                <td class="text-center" style="vertical-align: middle;">\
                    <div class="input-group-btn">\
                        <button id="button_delete_' + user_label + '" type="button" class="delete btn btn-sm btn-outline-secondary" title="Delete the account">\
                            <span class="bi bi-trash"></span>\
                            <span class="d-none d-xl-inline">Delete</span>\
                        </button>\
                        <button id="button_import_' + user_label + '" type="button" class="import btn btn-sm btn-outline-secondary" title="Import to client">\
                            <span class="bi bi-box-arrow-in-down"></span>\
                            <span class="d-none d-xl-inline">Import</span>\
                        </button>\
                    </div>\
                </td>\
            </tr>';
            $('#server_accounts_tbody').append(row);
            account_names[user_label] = user.userName;
            $('#button_token_' + user_label).click({name: user.userName, label: user_label, key: 'token'}, patch_user);
            $('#active_' + user_label).change({name: user.userName, label: user_label, key: 'active'}, patch_user);
            $('#button_delete_' + user_label).click({name: user.userName, token: user.token}, delete_user);
            $('#button_import_' + user_label).click({name: user.userName, token: user.token}, import_user);
        }
        // add form
        var row = '\
        <tr id="add_user" style="border-top: 2px solid lightgrey;">\
            <td class="text-center" style="vertical-align: middle;" width="150">\
                <input class="form-control form-control-sm" id="name" name="name" type="text"/>\
            </td>\
            <td style="vertical-align: middle;">\
                ' + roles_widget('new', []) + '\
            </td>\
            <td class="text-center" style="vertical-align: middle;">\
                <input class="form-control form-control-sm font-monospace" id="token" name="token" type="text" placeholder="Empty: generated"/>\
            </td>\
            <td class="text-center" style="vertical-align: middle;">\
                <input id="active" name="active" type="checkbox" class="form-check-input" checked disabled title="A new account is active"/>\
            </td>\
            <td class="text-center" style="vertical-align: middle;">\
                <button id="button_add_user" type="submit" class="submit btn btn-sm btn-outline-secondary">\
                    <span class="bi bi-plus-lg"></span>\
                    <span class="d-none d-xl-inline">&nbsp;Add</span>\
                </button>\
            </td>\
        </tr>';
        $('#server_accounts_tbody').append(row);
        $('#button_add_user').click(add_user);
    }

    function save_roles(widget) {
        // roles of an existing account are saved on the server at each change (not for the new account row)
        var label = widget.data('prefix');
        if (label in account_names) {
            patch_user({data: {name: account_names[label], label: label, key: 'roles'}});
        }
    }

    function patch_user(event) {
        $('#loading').show();
        var name = event.data.name;
        var key = event.data.key;
        var user_label = event.data.label;
        var token = $('#current_token_' + user_label).val();
        var value;
        if (key == 'roles') {
            value = checked_roles(user_label);
        } else if (key == 'active') {
            value = $('#active_' + user_label).is(':checked') ? 'true' : 'false';
        } else {
            value = $('#' + key + '_' + user_label).val();
        }
        console.log(name, key, value);
        $.ajax({
			url : server_url + scim_endpoint + '/Users/' + encodeURIComponent(name),
			type : 'POST',
			data:{
                [key]: value,
                ['user_token']: token,
            },
			dataType: "json",
			success : function(json) {
                $('#loading').hide();
				var what = (key == 'active') ? (json.active ? 'activated' : 'deactivated') : 'patched (' + key + ')';
				global.showMessage('User ' + json.userName + ' ' + what, 'success');
                get_users();
			},
            error : function(xhr, status, exception) {
                $('#loading').hide();
				console.log(exception);
				global.showMessage('Cannot patch user, not found or check admin token', 'danger');
                // show the values stored on the server
                get_users();
			}
		});
    }

    function add_user() {
        $('#loading').show();
        var name = $('#name').val();
        var roles = checked_roles('new');
        var token = $('#token').val();
        $.ajax({
			url : server_url + scim_endpoint + '/Users/',
			type : 'POST',
			data:{
                name: name,
                roles: roles,
                token: token,
            },
			dataType: "json",
			success : function(json) {
                $('#loading').hide();
				global.showMessage('User ' + json.userName + ' created', 'success');
                get_users();
			},
            error : function(xhr, status, exception) {
                $('#loading').hide();
				console.log(exception);
				global.showMessage('Cannot create user, check admin token', 'danger');
			}
		});
    }

    function delete_user(event) {
        var name = event.data.name;
        var token = event.data.token;
        var isOk = window.confirm("Delete the account " + name + " (token " + token.substring(0, 8) + "...)\nAre you sure?");
        if (isOk) {
            $('#loading').show();
            $.ajax({
                url : server_url + scim_endpoint + '/Users/' + encodeURIComponent(name) + '?token=' + encodeURIComponent(token),
                type : 'DELETE',
                success : function() {
                    $('#loading').hide();
                    global.showMessage('User ' + name + ' deleted', 'success');
                    get_users();
                },
                error : function(xhr, status, exception) {
                    $('#loading').hide();
                    console.log(exception);
                    global.showMessage('Cannot delete user (' + xhr.status + ': ' + (exception || status) + ')', 'danger');
                }
            });
        };
    }

    function import_user(event) {
        $('#loading').show();
        var name = event.data.name;
        var token = event.data.token;
        $.ajax({
    			url : client_endpoint + '/admin/add_client_user',
    			type : 'POST',
    			data:{
                    name: name,
                    token: token,
                },
    			success : function(resp) {
            $('#loading').hide();
            window.location.href = client_endpoint + "/admin/user/edit/?id=" + resp.user_id;
    			},
          error : function(xhr, status, exception) {
            $('#loading').hide();
            console.log(xhr);
            var msg = 'Cannot create user';
            if (xhr.status == 400) { msg += ' (missing email/token)'; }
            if (xhr.status == 409) { msg += ' (already exists)'; }
  		      global.showMessage(msg, 'warning');
		      }
	      });
    }


    $(document).ready( function() {

        // Get jobname/jobid
        server_url = $('#server_url').attr('value');
        server_endpoint = $('#server_endpoint').attr('value');
        client_endpoint = $('#client_endpoint').attr('value');
        scim_endpoint = $('#scim_endpoint').attr('value');

        // Get user list
        get_jobnames();

        // Actions
        $('#refresh_list').click(get_users);

        // Roles: list the roles to add when the dropdown opens, add a checked line when one is chosen
        $('#server_accounts_tbody').on('show.bs.dropdown', '.roles-widget .dropdown', function() {
            fill_add_role_menu($(this).closest('.roles-widget'));
        });
        $('#server_accounts_tbody').on('click', '.add-role', function(e) {
            e.preventDefault();
            var widget = $(this).closest('.roles-widget');
            widget.find('.roles-list').append(role_line(widget.data('prefix'), $(this).attr('data-role')));
            save_roles(widget);
        });
        $('#server_accounts_tbody').on('change', '.role-check', function() {
            save_roles($(this).closest('.roles-widget'));
        });

    });

})(jQuery);
