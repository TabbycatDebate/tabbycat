.. _upgrading:

=================
Updating Tabbycat
=================

Generally you only want to update copies of tab sites that are used on an ongoing basis for multiple tournaments, or if there is a bugfix release between when you setup your site and when the tournament is running.

.. note::

  Going from any version of Tabbycat 1 to any version of Tabbycat 2 has a more complicated upgrade process.

Updating a Local Copy
=====================

Assuming you haven't made any changes to the Tabbycat code, updating a locally installed copy should just be a matter of `downloading the latest source code <https://github.com/TabbycatDebate/tabbycat/releases/latest>`_ and replacing the existing files with the new ones. If you used git to download these files initially you can just pull down the latest copy of the master branch to do this.

You would then repeat the "Install Tabbycat" instructions for your original installation method.

.. _upgrade-heroku:

Updating on Heroku
==================

.. note:: For most users, we recommend starting a new site for every tournament, when you set up the tab for that tournament. There's generally not a pressing need to update Tabbycat after a tournament is concluded, and every time you deploy a new site, you'll be using the latest version at the time of deployment.

.. attention:: You should **always** :ref:`back up your database <backups>` before updating Tabbycat.

To update an existing Heroku-based Tabbycat app to the latest version, you need to *deploy* the current version of Tabbycat to your Heroku app. You can do this from the Heroku Dashboard, or from the command line if you have some background in Git.

Using the Heroku Dashboard
--------------------------

The easiest way to update a Heroku site is to create an account on Github and then to `'fork' <https://help.github.com/articles/fork-a-repo/>`_ the `Tabbycat repository <https://github.com/TabbycatDebate/tabbycat>`_.

Once you have done this you can login to your Heroku Dashboard, go to your app, and then navigate to the Deploy tab. In this tab, adjacent to *Deployment method* select the GitHub option. This will bring up a new 'Connect to GitHub' section where you can search for 'Tabbycat' to find the copy of the repository you made earlier and connect it.

  .. image:: images/deploying.png

Once connected a new *Manual deploy* section will appear. Make sure you select the *master* branch (not develop) and then click *Deploy Branch*. This will then show the app deploying and notify you when it has finished; which may take several minutes.

Using the command line
----------------------

The essence of it is that you need to `create a Git remote <https://devcenter.heroku.com/articles/git#creating-a-heroku-remote>`_ for your Heroku app (if you don't already have one), then `push to it <https://devcenter.heroku.com/articles/git#deploying-code>`_.

You'll need both Git and the Heroku CLI, and you'll need to be logged in to the Heroku CLI already.

1. Take a backup of your database::

    $ heroku pg:backups:capture

2. If you haven't already, clone our Git repository and check out the master branch::

    $ git clone https://github.com/TabbycatDebate/tabbycat.git
    $ cd tabbycat
    $ git checkout master

  If you've already cloned our Git repository, don't forget to pull so you're up to date::

    $ git checkout master
    $ git pull

3. Check to see if you have a Git remote already in place::

    $ git remote -v
    heroku  https://git.heroku.com/yourappname.git (fetch)
    heroku  https://git.heroku.com/yourappname.git (push)

  If you do, the name of the remote will be on the left (``heroku`` in the above example), and the URL of your Git repository will be on the right. In the example above, our Tabbycat site URL would be ``yourappname-suffix.herokuapp.com``; the Git remote URL is then ``https://git.heroku.com/yourappname.git``.

  If a Git remote URL for your Tabbycat site *doesn't* appear, then create one::

    $ heroku git:remote --app yourappname --remote heroku
    set git remote heroku to https://git.heroku.com/yourappname.git

  .. tip:: If you tab many tournaments, it'll probably be helpful to use a name other than ``heroku`` (say, ``yourappname``), so that you can manage multiple tournaments.

4. Push to Heroku::

    $ git push heroku master

  This will take a while to complete.

Upgrading from version 1 to version 2
=====================================

Tabbycat instances running 1.x cannot be upgraded to 2.0 using a simple migration. This is because all the migrations were regenerated in order to reduce how many there are. If you try to migrate an existing 1.x instance, it will fail with an ``InconsistentMigrationHistory`` error.

To upgrade, checkout the ``bea58288980eaf74e213d742b58e039167ed4379`` commit (which is before the migration deletion), delete the migration history using ``TRUNCATE django_migrations;`` in PostgreSQL, and then fake all the migrations using ``dj migrate --fake``. Afterwards, you can checkout ``master`` and run the newer migrations with ``dj migrate``.

Needless to say, this should only be done with extreme caution and copious backups.
